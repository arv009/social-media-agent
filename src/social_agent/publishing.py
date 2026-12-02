"""Publish approved drafts. Shared by the connectors (agent) and the Streamlit review page (you).

Every path goes through review_queue.require_approved, so an unapproved draft can never be posted.
Main path: Buffer (all platforms, scheduling). Fallback: Facebook/Instagram directly through Meta.
"""
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import buffer_api, image_host
from . import review_queue as rq
from .loaders.meta_api import MetaAPIError, MetaClient

SUPPORTED_PLATFORMS = ("facebook", "instagram")


class PublishError(Exception):
    pass


def publish_post(draft_id: int, client: MetaClient | None = None) -> str:
    """Publish or schedule an approved post draft. Returns a short status message."""
    try:
        draft = rq.require_approved(draft_id, kind="post")
    except PermissionError as e:
        raise PublishError(str(e)) from e
    if draft["platform"] not in SUPPORTED_PLATFORMS:
        raise PublishError(f"Posting to {draft['platform']} isn't connected yet (only Facebook and Instagram).")
    if draft["platform"] == "instagram" and not (draft["image_url"] or "").startswith("http"):
        raise PublishError("Instagram needs a public image URL. Export the design with the Canva connector "
                           "(export_design) and put that URL on the draft.")
    try:
        client = client or MetaClient()
        if draft["platform"] == "facebook":
            when = None
            if draft["suggested_time"]:
                t = datetime.fromisoformat(draft["suggested_time"])
                if (t - datetime.now()).total_seconds() > 15 * 60:  # Meta needs at least ~10 min lead time
                    when = int(t.timestamp())
            post_id = client.publish_facebook_post(draft["text"], scheduled_unix=when)
            status = "scheduled" if when else "published"
        else:
            post_id = client.publish_instagram_image(draft["image_url"], draft["text"])
            status = "published"
    except (MetaAPIError, ValueError) as e:
        rq.mark_done(draft_id, "failed")
        raise PublishError(str(e)) from e
    rq.mark_done(draft_id, status, external_id=post_id)
    return f"Draft #{draft_id} {status} on {draft['platform']} (post id {post_id})."


def send_reply(draft_id: int, client: MetaClient | None = None) -> str:
    """Post an approved comment reply. Returns a short status message."""
    try:
        draft = rq.require_approved(draft_id, kind="reply")
    except PermissionError as e:
        raise PublishError(str(e)) from e
    try:
        client = client or MetaClient()
        reply_id = client.reply_to_comment(draft["reply_to_comment_id"], draft["text"], draft["platform"])
    except (MetaAPIError, ValueError) as e:
        rq.mark_done(draft_id, "failed")
        raise PublishError(str(e)) from e
    rq.mark_done(draft_id, "published", external_id=reply_id)
    return f"Reply draft #{draft_id} posted (reply id {reply_id})."


# ---------- Buffer (main path) ----------

ROOT = Path(__file__).resolve().parents[2]


from .timeutil import local_tz  # noqa: E402  (kept here for existing imports)


def _public(url_or_path: str) -> str:
    """A public link for an image: Cloudinary uploads for project files, links are kept."""
    if url_or_path.startswith("http"):
        return url_or_path
    local = ROOT / url_or_path
    if not local.is_file():
        raise PublishError(f"Graphic not found: {url_or_path}")
    return image_host.upload(local)


def _carousel_pdf(slides: list[str], draft_id: int) -> Path:
    """Combine the slide images (links or project files) into one PDF."""
    import tempfile

    import requests

    from . import graphics

    files = []
    tmp = Path(tempfile.mkdtemp())
    for i, s in enumerate(slides, start=1):
        if s.startswith("http"):
            resp = requests.get(s, timeout=60)
            if resp.status_code != 200:
                raise PublishError(f"Couldn't download slide {i} ({resp.status_code}).")
            f = tmp / f"slide{i:02d}.png"
            f.write_bytes(resp.content)
            files.append(f)
        else:
            files.append(ROOT / s)
    return graphics.make_pdf(files, filename=f"{datetime.now():%Y%m%d-%H%M%S}-carousel-draft{draft_id}.pdf")


def _pdf_title(draft: dict) -> str:
    spec = rq.graphic_spec(draft) or {}
    title = spec.get("title") or next((s.get("headline") for s in spec.get("slides", []) if s.get("headline")), "")
    return (title or draft["text"].split("\n")[0])[:100]


def schedule_with_buffer(draft_id: int, use_queue: bool = False) -> str:
    """Upload the approved graphic to Cloudinary (if it's a local file) and schedule the post in Buffer:
    at the draft's suggested time, or in the next Buffer queue slot when there's no future time / use_queue.
    Carousels go to LinkedIn as one PDF document and to Instagram/Facebook as several images."""
    try:
        draft = rq.require_approved(draft_id, kind="post")
    except PermissionError as e:
        raise PublishError(str(e)) from e
    image_url = draft.get("image_url")
    slides = rq.slide_urls(draft)
    document = None
    try:
        if slides:
            originals = slides
            slides = [_public(s) for s in slides]
            image_url = slides[0]
            if draft["platform"] == "linkedin":
                pdf_url = image_host.upload(_carousel_pdf(originals, draft_id))
                document = {"url": pdf_url, "title": _pdf_title(draft), "thumbnailUrl": slides[0]}
        elif image_url:
            image_url = _public(image_url)
        client = buffer_api.BufferClient()
        channel = client.channel_for(draft["platform"], buffer_api.preferred_channels().get(draft["platform"]))
        due = None
        if draft.get("suggested_time") and not use_queue:
            t = datetime.fromisoformat(draft["suggested_time"])
            t = t if t.tzinfo else t.replace(tzinfo=local_tz())
            if t > datetime.now(t.tzinfo) + timedelta(minutes=5):
                due = t
        post = client.create_post(channel["id"], draft["text"], image_url=image_url, due_at=due,
                                  platform=draft["platform"], image_urls=slides or None, document=document)
    except (buffer_api.BufferError, image_host.ImageHostError, PublishError) as e:
        rq.set_publish_result(draft_id, "failed", image_url=image_url if image_url else None,
                              slide_urls=slides or None)
        raise PublishError(str(e)) from e
    rq.set_publish_result(draft_id, "scheduled", external_id=post["id"], channel_id=channel["id"], image_url=image_url,
                          slide_urls=slides or None, pdf_url=document["url"] if document else None)
    when = f"for {due:%a %d %b, %I:%M %p}" if due else "in your Buffer queue"
    kind = " as a PDF carousel" if document else (f" as a {len(slides)}-image carousel" if slides else "")
    return f"Draft #{draft_id} scheduled{kind} on {channel.get('displayName') or channel.get('name')} {when}."
