"""Google Drive access for the agent.

Preferred: the robot (service) account from GOOGLE_SERVICE_ACCOUNT_JSON, the same one used for the Google
Sheet. Share your brand-docs folder with its email and the agent can search and read those files. It never
expires and needs no Connect button. Robot accounts have no Drive storage of their own, so they can read
but not upload.

Fallback: a personal Google sign-in (secrets/google_token.json from the Connect button), which can also
upload, but expires every 7 days while the Google app is in Testing mode.
"""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN_PATH = ROOT / "secrets/google_token.json"
READ_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
SIGNIN_SCOPES = ["https://www.googleapis.com/auth/drive.readonly", "https://www.googleapis.com/auth/drive.file"]


class DriveError(Exception):
    pass


def _robot_info() -> dict | None:
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def mode() -> str | None:
    """'signin' (personal Google login), 'robot' (service account) or None."""
    if TOKEN_PATH.exists():
        return "signin"
    return "robot" if _robot_info() else None


def robot_email() -> str | None:
    return (_robot_info() or {}).get("client_email")


def project_id() -> str | None:
    return (_robot_info() or {}).get("project_id")


def can_upload() -> bool:
    return mode() == "signin"


def build_service():
    from googleapiclient.discovery import build

    m = mode()
    if m == "signin":
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SIGNIN_SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            from . import state_store
            state_store.write(TOKEN_PATH, creds.to_json())
    elif m == "robot":
        from google.oauth2.service_account import Credentials

        creds = Credentials.from_service_account_info(_robot_info(), scopes=READ_SCOPES)
    else:
        raise DriveError("Google Drive isn't set up. Add the robot account (GOOGLE_SERVICE_ACCOUNT_JSON) and share "
                         "a folder with it.")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def explain(e: Exception) -> str:
    """Turn a Google error into a plain next step."""
    msg = str(e)
    if "SERVICE_DISABLED" in msg or "has not been used" in msg or "is disabled" in msg:
        return ("The Google Drive API isn't enabled. Enable it at console.cloud.google.com/apis/library/"
                f"drive.googleapis.com?project={project_id() or 'your-project'}, wait a minute, then try again.")
    if "storageQuota" in msg or "storage quota" in msg.lower():
        return "The robot account can read your shared files but can't upload new ones (it has no Drive storage)."
    if "404" in msg or "notFound" in msg or "403" in msg:
        who = robot_email() if mode() == "robot" else "your Google account"
        return f"That file or folder isn't shared with {who}. Open it in Google Drive, click Share and add it."
    return f"Google Drive error: {msg[:200]}"


def test() -> list[str]:
    """Names of up to 10 files the agent can see (to confirm sharing worked)."""
    try:
        res = build_service().files().list(q="trashed = false", pageSize=10, fields="files(name)",
                                           orderBy="modifiedTime desc").execute()
    except DriveError:
        raise
    except Exception as e:  # noqa: BLE001
        raise DriveError(explain(e)) from e
    return [f["name"] for f in res.get("files", [])]
