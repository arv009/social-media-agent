"""Keep the ML model learning from your real results.

Buffer is the source of truth for published posts and their metrics, so after any restart the app can
pull them again (sync_from_buffer) and retrain (retrain). Until there are MIN_REAL real posts, the model
also uses the bundled sample data, and everything built from it is labelled as sample-based.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import model as m
from .features import build_features
from .schema import combine

ROOT = Path(__file__).resolve().parents[2]
POSTS_CSV = ROOT / "data/processed/posts.csv"
SAMPLE_CSV = ROOT / "data/sample/posts_sample.csv"
MODEL_PATH = ROOT / "models/engagement_model.joblib"
COMPARISON_CSV = ROOT / "models/model_comparison.csv"
INSIGHTS_TXT = ROOT / "data/processed/insights_prompt.txt"
META_JSON = ROOT / "models/training_meta.json"
MIN_REAL = 30  # real posts needed before the sample data is left out


def _base_posts() -> pd.DataFrame:
    if POSTS_CSV.exists():
        return pd.read_csv(POSTS_CSV)
    return pd.read_csv(SAMPLE_CSV) if SAMPLE_CSV.exists() else pd.DataFrame()


def load_posts() -> pd.DataFrame:
    """All posts for learning: Buffer/sample data plus LinkedIn analytics exports you imported."""
    base = _base_posts()
    try:
        from .linkedin_export import imported_posts
        extra = imported_posts()
    except Exception:  # noqa: BLE001  (an unreachable sheet shouldn't stop training on the rest)
        extra = pd.DataFrame()
    if extra.empty:
        return base
    return combine(base, extra) if not base.empty else extra


def data_counts(df: pd.DataFrame | None = None) -> dict:
    df = load_posts() if df is None else df
    if df.empty:
        return {"real": 0, "sample": 0}
    sample = int((df["source"] == "sample").sum())
    return {"real": len(df) - sample, "sample": sample}


def training_frame(df: pd.DataFrame | None = None) -> tuple[pd.DataFrame, str]:
    """The rows the model and insights should use, and the mode: 'real' or 'sample'."""
    df = load_posts() if df is None else df
    real = df[df["source"] != "sample"]
    if len(real) >= MIN_REAL:
        return real, "real"
    return df, "sample"


def insights_note(mode: str, counts: dict) -> str:
    if mode == "real":
        return f"Based on {counts['real']} of your real posts."
    return (f"NOTE: based mostly on SAMPLE (example) data, not this account's real results "
            f"({counts['real']} real posts so far; {MIN_REAL} needed). Treat it as general guidance only.")


def sync_from_buffer(limit: int = 300) -> int:
    """Add your published posts and their metrics from Buffer to the dataset. Returns how many came back."""
    from .buffer_api import BufferClient

    new = BufferClient().sent_posts_frame(limit=limit)
    if new.empty:
        return 0
    existing = _base_posts()
    POSTS_CSV.parent.mkdir(parents=True, exist_ok=True)
    combine(existing, new).to_csv(POSTS_CSV, index=False)
    return len(new)


def retrain() -> dict:
    """Train the candidate models, keep the best, refresh the insights, and record what was used."""
    df, mode = training_frame()
    counts = data_counts()
    feats = build_features(df)
    if len(feats) < 20:
        raise ValueError(f"Only {len(feats)} usable posts (with impressions); need at least 20 to train.")
    train, test = m.time_split(feats)
    table, fitted = m.compare_models(train, test)
    best_name = table.drop("Baseline (platform average)").index[0]
    final = m.candidate_models()[best_name].fit(feats[m.FEATURES], feats[m.TARGET])  # refit on all rows
    m.save(final, MODEL_PATH)
    table.to_csv(COMPARISON_CSV)
    insights = m.insights_to_prompt(m.generate_insights(feats), note=insights_note(mode, counts))
    INSIGHTS_TXT.parent.mkdir(parents=True, exist_ok=True)
    INSIGHTS_TXT.write_text(insights)
    meta = {"trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": mode,
            "rows_used": int(len(feats)), "real_posts": counts["real"], "sample_posts": counts["sample"],
            "best_model": best_name, "metrics": {k: round(float(v), 4) for k, v in table.loc[best_name].items()},
            "baseline": {k: round(float(v), 4) for k, v in table.loc["Baseline (platform average)"].items()}}
    META_JSON.write_text(json.dumps(meta, indent=2))
    return meta


def status() -> dict | None:
    try:
        return json.loads(META_JSON.read_text())
    except (FileNotFoundError, ValueError):
        return None


def sync_and_retrain() -> dict:
    """What the app runs on start (and the Insights page button): pull from Buffer, then retrain."""
    pulled = sync_from_buffer()
    meta = retrain()
    meta["pulled_from_buffer"] = pulled
    return meta
