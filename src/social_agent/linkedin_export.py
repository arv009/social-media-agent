"""Import LinkedIn analytics exports (.xlsx) into the training data and the follower/audience history.

Two export types from LinkedIn (Analytics > Download):
- Post performance (sheet "POST PERFORMANCE"): one row per post with impressions, reach, reactions,
  comments, reposts, saves, sends.
- Aggregate analytics (sheets "MOST RECENT POSTS", "FOLLOWERS", "AUDIENCE DEMOGRAPHICS", ...): recent posts,
  total followers and new followers per day, and who your audience is.

The exports have no captions or posting times: the post text is the words from the post's link and the time
is unknown (only the date), so those rows teach the model about media type, day and results, not wording or
hour. Posts are stored in the Google Sheet ("LinkedInPosts" tab) when it's set up, else data/raw (local only).
"""
import io
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from . import linkedin_stats, sheets_store
from .schema import STANDARD_COLUMNS, combine, to_standard

ROOT = Path(__file__).resolve().parents[2]
POSTS_FILE = ROOT / "data/raw/linkedin_posts.csv"
AUDIENCE_FILE = ROOT / "data/raw/linkedin_audience.json"
POSTS_TAB, AUDIENCE_TAB = "LinkedInPosts", "LinkedInAudience"
SOURCE = "linkedin_export"
AUDIENCE_COLUMNS = ["category", "value", "percentage", "kind", "as_of"]
MEDIA = {"text": "none", "image": "image", "video": "video", "document": "carousel", "carousel": "carousel",
         "poll": "poll", "article": "article", "repost": "repost", "event": "event"}


class ImportError_(Exception):
    pass


def _num(v) -> float | None:
    s = str(v).replace(",", "").strip()
    if s in ("", "nan", "None", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _date(v) -> date | None:
    if isinstance(v, (datetime, pd.Timestamp)):
        return v.date()
    try:
        return datetime.strptime(str(v).strip(), "%m/%d/%Y").date()
    except ValueError:
        return None


def _slug_text(url: str) -> str:
    """Words from the post link, e.g. .../posts/name_marketing-smallbusiness-share-753...-R6mh -> 'marketing smallbusiness'."""
    m = re.search(r"/posts/[^_/]+_([^/?]+)", url)
    if not m:
        return ""
    words = m.group(1).split("-")
    cut = next((i for i, w in enumerate(words) if w.isdigit() and len(w) > 10), len(words))
    words = [w for w in words[:cut] if w not in ("share", "activity", "ugcPost")]
    return " ".join(words)


def _header_table(raw: pd.DataFrame, first_col: str) -> pd.DataFrame | None:
    """The table that starts at the row whose first cell is `first_col`."""
    col0 = raw[0].astype(str).str.strip()
    hits = col0[col0 == first_col].index
    if not len(hits):
        return None
    start = hits[0]
    table = raw.iloc[start + 1:].copy()
    table.columns = [str(c).strip() for c in raw.iloc[start]]
    return table[table[first_col].notna() & (table[first_col].astype(str).str.strip() != "")]


def _posts(table: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for _, r in table.iterrows():
        url = str(r.get("Post URL", "")).strip()
        day = _date(r.get("Post Publish Date"))
        if not url.startswith("http") or not day:
            continue
        sends = _num(r.get("Sends")) or 0
        rows.append({
            "post_id": url.split("?")[0], "platform": "linkedin", "posted_at": pd.Timestamp(day),
            "text": _slug_text(url),
            "media_type": MEDIA.get(str(r.get("Post type", "")).strip().lower(), "none"),
            "impressions": _num(r.get("Impressions")), "reach": _num(r.get("Members reached")),
            "likes": _num(r.get("Reactions")), "comments": _num(r.get("Comments")),
            "shares": (_num(r.get("Reposts")) or 0) + sends, "clicks": None, "saves": _num(r.get("Saves")),
            "source": SOURCE})
    return to_standard(pd.DataFrame(rows, columns=STANDARD_COLUMNS), SOURCE) if rows else pd.DataFrame()


def parse(data: bytes | str | Path) -> dict:
    """Read one export file. Returns posts (standard table), followers_total, followers_date,
    new_followers [(date, n)], audience rows."""
    try:
        sheets = pd.read_excel(io.BytesIO(data) if isinstance(data, bytes) else data, sheet_name=None,
                               header=None, dtype=str)
    except Exception as e:  # noqa: BLE001  (bad or non-Excel file)
        raise ImportError_(f"Couldn't read that file as an Excel export ({e}).") from e
    out = {"posts": pd.DataFrame(), "followers_total": None, "followers_date": None, "new_followers": [],
           "audience": []}
    for name in ("POST PERFORMANCE", "MOST RECENT POSTS"):
        if name in sheets:
            table = _header_table(sheets[name], "Post URL")
            if table is not None:
                out["posts"] = combine(out["posts"], _posts(table)) if not out["posts"].empty else _posts(table)
    if "FOLLOWERS" in sheets:
        raw = sheets["FOLLOWERS"]
        first = str(raw.iloc[0, 0])
        m = re.search(r"(\d{1,2}/\d{1,2}/\d{4})", first)
        if m and _num(raw.iloc[0, 1]) is not None:
            out["followers_total"], out["followers_date"] = int(_num(raw.iloc[0, 1])), _date(m.group(1))
        table = _header_table(raw, "Date")
        if table is not None:
            out["new_followers"] = [(_date(r["Date"]), int(_num(r["New followers"]) or 0))
                                    for _, r in table.iterrows() if _date(r["Date"])]
    for name, kind in (("AUDIENCE DEMOGRAPHICS", "followers"), ("CONTENT DEMOGRAPHICS", "post viewers")):
        if name in sheets:
            table = _header_table(sheets[name], "Top Demographics")
            if table is not None:
                out["audience"] += [{"category": str(r["Top Demographics"]), "value": str(r["Value"]),
                                     "percentage": str(r["Percentage"]), "kind": kind}
                                    for _, r in table.iterrows()]
    if out["posts"].empty and out["followers_total"] is None and not out["audience"]:
        raise ImportError_("This doesn't look like a LinkedIn analytics export (no posts, followers or audience).")
    return out


# ---------- storage ----------

_cache: dict = {}


def imported_posts(max_age: float = 120) -> pd.DataFrame:
    """Every LinkedIn post imported so far (empty table if none). Cached for a couple of minutes."""
    import time

    hit = _cache.get("posts")
    if hit and time.time() - hit[0] < max_age:
        return hit[1].copy()
    df = _read_posts()
    _cache["posts"] = (time.time(), df)
    return df.copy()


def _read_posts() -> pd.DataFrame:
    if sheets_store.configured():
        try:
            rows = sheets_store.read_rows(POSTS_TAB, STANDARD_COLUMNS)
        except sheets_store.SheetsError:
            rows = []
        return to_standard(pd.DataFrame(rows), SOURCE) if rows else pd.DataFrame(columns=STANDARD_COLUMNS)
    if POSTS_FILE.exists():
        return pd.read_csv(POSTS_FILE)
    return pd.DataFrame(columns=STANDARD_COLUMNS)


def _save_posts(new: pd.DataFrame) -> int:
    existing = imported_posts(max_age=0)
    merged = combine(existing, new) if not existing.empty else new  # newer export wins for the same post
    if sheets_store.configured():
        rows = merged.assign(posted_at=merged["posted_at"].astype(str)).astype(object)
        rows = rows.where(pd.notna(rows), None)
        sheets_store.replace_rows(POSTS_TAB, STANDARD_COLUMNS, rows.to_dict("records"))
    else:
        POSTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        merged.to_csv(POSTS_FILE, index=False)
    _cache.pop("posts", None)
    return len(merged)


def audience() -> list[dict]:
    if sheets_store.configured():
        try:
            return sheets_store.read_rows(AUDIENCE_TAB, AUDIENCE_COLUMNS)
        except sheets_store.SheetsError:
            return []
    try:
        return json.loads(AUDIENCE_FILE.read_text())
    except (FileNotFoundError, ValueError):
        return []


def _save_audience(rows: list[dict], as_of: date | None) -> None:
    rows = [{**r, "as_of": (as_of or date.today()).isoformat()} for r in rows]
    if sheets_store.configured():
        sheets_store.replace_rows(AUDIENCE_TAB, AUDIENCE_COLUMNS, rows)
    else:
        AUDIENCE_FILE.parent.mkdir(parents=True, exist_ok=True)
        AUDIENCE_FILE.write_text(json.dumps(rows, indent=2))


def _save_followers(total: int, on: date, new_per_day: list[tuple[date, int]]) -> int:
    """Save the total for `on`, plus earlier days worked back from new followers per day (only for days that
    have no saved numbers yet, so screenshot entries are never overwritten)."""
    have = {str(r["date"]) for r in linkedin_stats.history()}
    gained = dict(new_per_day)
    totals = {on: total}
    day = on
    while day in gained:  # end of yesterday = end of today minus today's new followers
        totals[day - timedelta(days=1)] = totals[day] - gained[day]
        day -= timedelta(days=1)
    saved = 0
    for day, value in sorted(totals.items()):
        if day == on or day.isoformat() not in have:
            linkedin_stats.save({"total_followers": int(value), "period": "LinkedIn export"}, on=day)
            saved += 1
    return saved


def import_files(files: list[tuple[str, bytes | str | Path]]) -> dict:
    """Parse and store several exports. Returns a summary for the user."""
    posts, audience_rows, followers = [], [], None
    new_followers: list[tuple[date, int]] = []
    for name, data in files:
        try:
            p = parse(data)
        except ImportError_ as e:
            raise ImportError_(f"{name}: {e}") from e
        if not p["posts"].empty:
            posts.append(p["posts"])
        if p["audience"]:
            audience_rows = p["audience"]
        if p["followers_total"] is not None and (followers is None or p["followers_date"] > followers[1]):
            followers = (p["followers_total"], p["followers_date"])
        new_followers += p["new_followers"]
    summary = {"posts_in_files": 0, "posts_total": len(imported_posts()), "follower_days": 0,
               "followers": None, "audience_rows": 0}
    if posts:
        new = combine(*posts)
        summary["posts_in_files"] = len(new)
        summary["posts_total"] = _save_posts(new)
    if followers:
        summary["followers"] = followers[0]
        summary["follower_days"] = _save_followers(followers[0], followers[1], new_followers)
    if audience_rows:
        _save_audience(audience_rows, followers[1] if followers else None)
        summary["audience_rows"] = len(audience_rows)
    return summary


def audience_summary(limit: int = 3) -> str:
    """A few lines about the audience for the AI writer, e.g. 'Industry: IT Services (15%), ...'."""
    rows = audience()
    if not rows:
        return ""
    lines = []
    for kind in ("followers", "post viewers"):
        by_cat: dict[str, list[str]] = {}
        for r in rows:
            if r.get("kind") == kind:
                by_cat.setdefault(str(r["category"]), []).append(f"{r['value']} ({r['percentage']})")
        if by_cat:
            parts = "; ".join(f"{cat}: {', '.join(vals[:limit])}" for cat, vals in by_cat.items()
                              if cat not in ("Company",))
            lines.append(f"LinkedIn {kind}: {parts}.")
    return "\n".join(lines)
