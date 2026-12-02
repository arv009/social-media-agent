"""Upload approved graphics to Cloudinary so Buffer gets a public, permanent image link.

Free plan is enough. Settings: CLOUDINARY_URL (cloudinary://API_KEY:API_SECRET@CLOUD_NAME, shown on the
Cloudinary dashboard), or CLOUDINARY_CLOUD_NAME + CLOUDINARY_API_KEY + CLOUDINARY_API_SECRET.
Uses Cloudinary's signed upload API; the returned delivery URL (https://res.cloudinary.com/...) doesn't expire.
"""
import hashlib
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import requests


class ImageHostError(Exception):
    pass


def _clean_url() -> str:
    """CLOUDINARY_URL as pasted, minus common copy-paste extras (the 'CLOUDINARY_URL=' prefix, quotes, spaces)."""
    url = (os.getenv("CLOUDINARY_URL") or "").strip().strip("'\"").strip()
    if url.upper().startswith("CLOUDINARY_URL="):
        url = url.split("=", 1)[1].strip().strip("'\"")
    return url


def problem() -> str | None:
    """Why Cloudinary isn't usable yet, in plain words (None when it's fine)."""
    url = _clean_url()
    if not url and not os.getenv("CLOUDINARY_CLOUD_NAME"):
        return "CLOUDINARY_URL isn't in Secrets yet (or the app hasn't reloaded them: Reboot the app)."
    if url:
        if not url.startswith("cloudinary://"):
            return "CLOUDINARY_URL should start with cloudinary:// . Copy the API environment variable again."
        if "*" in url or "<" in url or "API_SECRET" in url or "API_KEY" in url:
            return ("CLOUDINARY_URL still has a placeholder or hidden secret (*** or <your_api_secret>). In Cloudinary, "
                    "click the eye icon to reveal the API secret, then copy it again.")
        u = urlparse(url)
        if not (u.username and u.password and u.hostname):
            return "CLOUDINARY_URL should look like cloudinary://API_KEY:API_SECRET@CLOUD_NAME."
    return None if _config() else "Cloudinary settings are incomplete."


def _config() -> tuple[str, str, str] | None:
    url = _clean_url()
    if url and not ("*" in url or "<" in url or "API_SECRET" in url or "API_KEY" in url):
        u = urlparse(url)
        if u.scheme == "cloudinary" and u.username and u.password and u.hostname:
            return u.hostname, u.username, u.password
    name, key, secret = (os.getenv("CLOUDINARY_CLOUD_NAME"), os.getenv("CLOUDINARY_API_KEY"),
                         os.getenv("CLOUDINARY_API_SECRET"))
    return (name, key, secret) if name and key and secret else None


def configured() -> bool:
    return _config() is not None


def upload(path: Path, folder: str = "social-media-agent") -> str:
    """Upload a local image and return its permanent HTTPS URL."""
    cfg = _config()
    if not cfg:
        raise ImageHostError("Cloudinary isn't set up. Add CLOUDINARY_URL from your Cloudinary dashboard.")
    cloud, key, secret = cfg
    params = {"folder": folder, "timestamp": str(int(time.time()))}
    to_sign = "&".join(f"{k}={params[k]}" for k in sorted(params)) + secret
    params.update(api_key=key, signature=hashlib.sha1(to_sign.encode()).hexdigest())
    with open(path, "rb") as f:
        resp = requests.post(f"https://api.cloudinary.com/v1_1/{cloud}/image/upload", data=params,
                             files={"file": (Path(path).name, f)}, timeout=120)
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code >= 400 or "secure_url" not in data:
        msg = (data.get("error") or {}).get("message") or resp.text[:200]
        raise ImageHostError(f"Cloudinary upload failed: {msg}")
    url = data["secure_url"]
    if Path(path).suffix.lower() == ".pdf":
        check = requests.head(url, timeout=30, allow_redirects=True)
        if check.status_code in (401, 403):
            raise ImageHostError("Cloudinary blocks PDF links on this account. In Cloudinary go to Settings > "
                                 "Security, turn on 'Allow delivery of PDF and ZIP files', save, then try again.")
    return url


def test_pdf_delivery() -> str:
    """Upload a one-page test PDF and check Cloudinary lets people open it (needed for LinkedIn carousels)."""
    import tempfile

    from PIL import Image

    tmp = Path(tempfile.mkdtemp()) / "pdf-check.pdf"
    Image.new("RGB", (200, 200), "#050D31").save(tmp, "PDF")
    return upload(tmp, folder="social-media-agent/checks")
