"""Hand-edit a post graphic in Canva, then bring the edited version back into the review queue.

1. send(): uploads the current graphic to Canva as a new design and returns its id and edit link.
2. The reviewer changes anything in Canva (colors, fonts, positions).
3. pull_back(): exports the design as PNG into data/exports so it can replace the post's image.

Works on any Canva plan (uploads, designs and exports don't need Pro).
"""
import tempfile
from datetime import datetime
from pathlib import Path

import requests

from .canva_api import TOKEN_PATH, CanvaClient, CanvaError, download
from .graphics import EXPORT_DIR, SIZES

ROOT = Path(__file__).resolve().parents[2]


def connected() -> bool:
    return TOKEN_PATH.exists()


def _local_copy(image: str) -> Path:
    """The graphic as a local file: project paths are used as-is, links (Cloudinary) are downloaded."""
    if image.startswith(("http://", "https://")):
        resp = requests.get(image, timeout=60)
        if resp.status_code != 200:
            raise CanvaError(f"Couldn't download the current graphic ({resp.status_code}).")
        tmp = Path(tempfile.mkdtemp()) / "graphic.png"
        tmp.write_bytes(resp.content)
        return tmp
    path = (ROOT / image).resolve()
    if not path.is_file():
        raise CanvaError("The current graphic file is missing. Regenerate the graphic first.")
    return path


def send(image: str, title: str, platform: str) -> tuple[str, str]:
    """Create a Canva design from the graphic. Returns (design_id, edit_url)."""
    w, h = SIZES.get(platform, (1080, 1080))
    client = CanvaClient()
    asset_id = client.upload_asset(_local_copy(image), name=title)
    design = client.create_design(title, w, h, asset_id=asset_id)
    return design["id"], design["urls"]["edit_url"]


def pull_back(design_id: str, platform: str, draft_id: int) -> Path:
    """Export the (edited) Canva design as PNG and return the local file."""
    urls = CanvaClient().export_png(design_id, width=SIZES.get(platform, (1080, 1080))[0])
    return download(urls[0], EXPORT_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-canva-draft{draft_id}.png")
