"""Keep small app files (Connect-button logins, chosen Buffer channels) across Streamlit restarts.

Files are written locally as usual and mirrored, encrypted, to an "AppState" tab in the Google Sheet.
When the app starts on a fresh disk, missing files are restored from the sheet.
Encryption key: STATE_ENCRYPTION_KEY, or derived from APP_PASSWORD. Changing it means reconnecting.
"""
import base64
import hashlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import sheets_store

ROOT = Path(__file__).resolve().parents[2]
TAB = "AppState"
HEADER = ["key", "value", "updated_at"]


def _fernet():
    from cryptography.fernet import Fernet

    secret = os.getenv("STATE_ENCRYPTION_KEY") or os.getenv("APP_PASSWORD")
    if not secret:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("social-agent:" + secret).encode()).digest()))


def enabled() -> bool:
    return sheets_store.configured() and _fernet() is not None


def _key(path: Path) -> str:
    return str(Path(path).resolve().relative_to(ROOT))


def _mirror(path: Path, text: str) -> None:
    if not enabled():
        return
    try:
        value = _fernet().encrypt(text.encode()).decode() if text else ""
        sheets_store.upsert_row(TAB, HEADER, "key", {"key": _key(path), "value": value,
                                                     "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    except Exception as e:  # noqa: BLE001 - never break a login because the backup failed
        print(f"state_store: couldn't back up {path.name}: {e}", file=sys.stderr)


def write(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _mirror(path, text)


def delete(path: Path) -> None:
    Path(path).unlink(missing_ok=True)
    _mirror(Path(path), "")


def restore_missing() -> list[str]:
    """Bring back files that exist in the sheet but not on disk. Returns the restored keys."""
    if not enabled():
        return []
    from cryptography.fernet import InvalidToken

    restored = []
    try:
        rows = sheets_store.read_rows(TAB, HEADER)
    except sheets_store.SheetsError:
        return []
    for row in rows:
        key, value = row.get("key"), row.get("value")
        if not key or not value:
            continue
        path = (ROOT / str(key)).resolve()
        if ROOT not in path.parents or path.exists():
            continue
        try:
            text = _fernet().decrypt(str(value).encode()).decode()
        except InvalidToken:
            continue  # encrypted with an older key: reconnect that account
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        restored.append(str(key))
    return restored
