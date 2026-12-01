"""Permanent storage in a Google Sheet (Streamlit Cloud's disk resets on every restart).

Uses a Google service account: a robot account only this app uses. Setup:
  1. Google Cloud Console: enable the Google Sheets API, create a service account, add a JSON key.
  2. Create a Google Sheet and share it with the service account's email (Editor).
  3. Secrets: DATA_SHEET_URL = "<the sheet's link>" and the key as GOOGLE_SERVICE_ACCOUNT_JSON
     (or as a [gcp_service_account] section).
Each kind of data gets its own tab, created automatically with a header row.
"""
import json
import os
import re

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


class SheetsError(Exception):
    pass


def sheet_id() -> str | None:
    raw = os.getenv("DATA_SHEET_URL") or os.getenv("DATA_SHEET_ID") or ""
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", raw)
    return m.group(1) if m else (raw.strip() or None)


def _service_account_info() -> dict | None:
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError as e:
        raise SheetsError("GOOGLE_SERVICE_ACCOUNT_JSON isn't valid JSON. Paste the whole key file between "
                          "triple quotes in Secrets.") from e


def configured() -> bool:
    return bool(sheet_id() and os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON"))


def service_account_email() -> str | None:
    try:
        info = _service_account_info()
    except SheetsError:
        return None
    return info.get("client_email") if info else None


_service = None


def _sheets():
    global _service
    if _service is None:
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build

        info = _service_account_info()
        if not info or not sheet_id():
            raise SheetsError("Google Sheets isn't set up (DATA_SHEET_URL and GOOGLE_SERVICE_ACCOUNT_JSON).")
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
        _service = build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets()
    return _service


def _call(request):
    try:
        return request.execute()
    except Exception as e:  # noqa: BLE001 - turn Google errors into one readable message
        msg = str(e)
        # Check "API not enabled" first: Google reports it as a 403 too.
        if "SERVICE_DISABLED" in msg or "has not been used" in msg or "is disabled" in msg:
            project = (_service_account_info() or {}).get("project_id", "your project")
            raise SheetsError("The Google Sheets API isn't enabled. Enable it at console.cloud.google.com/apis/library/"
                              f"sheets.googleapis.com?project={project}, wait a minute, then test again.") from e
        if "403" in msg or "PERMISSION_DENIED" in msg:
            raise SheetsError(f"No access to the sheet. Open the sheet in DATA_SHEET_URL, click Share and add "
                              f"{service_account_email()} as Editor.") from e
        if "404" in msg:
            raise SheetsError("Sheet not found. Check that DATA_SHEET_URL is the full link to your sheet.") from e
        raise SheetsError(f"Google Sheets error: {msg[:200]}") from e


def _ensure_tab(tab: str, header: list[str]) -> None:
    meta = _call(_sheets().get(spreadsheetId=sheet_id(), fields="sheets.properties.title"))
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    if tab not in titles:
        _call(_sheets().batchUpdate(spreadsheetId=sheet_id(),
                                    body={"requests": [{"addSheet": {"properties": {"title": tab}}}]}))
    _call(_sheets().values().update(spreadsheetId=sheet_id(), range=f"'{tab}'!A1",
                                    valueInputOption="RAW", body={"values": [header]}))


def read_rows(tab: str, header: list[str]) -> list[dict]:
    """All rows of a tab as dicts (numbers converted back from text)."""
    data = _call(_sheets().values().get(spreadsheetId=sheet_id(), range=f"'{tab}'!A1:ZZ"))
    values = data.get("values", [])
    if not values:
        return []
    cols = values[0]
    rows = []
    for raw in values[1:]:
        row = {}
        for i, col in enumerate(cols):
            v = raw[i] if i < len(raw) else ""
            row[col] = _parse(v)
        if any(v is not None for v in row.values()):
            rows.append(row)
    return rows


def upsert_row(tab: str, header: list[str], key: str, row: dict) -> None:
    """Insert the row, or replace the existing row with the same value in column `key`."""
    try:
        existing = _call(_sheets().values().get(spreadsheetId=sheet_id(), range=f"'{tab}'!A1:ZZ")).get("values", [])
    except SheetsError as e:
        if "Unable to parse range" in str(e) or "not found" in str(e).lower():
            existing = []
        else:
            raise
    if not existing or existing[0] != header:
        _check_ours(tab, existing[0] if existing else [], header)
        _ensure_tab(tab, header)
        existing = [header] + existing[1:] if existing else [header]
    values = [["" if row.get(c) is None else row.get(c) for c in header]]
    k = header.index(key)
    for i, r in enumerate(existing[1:], start=2):
        if len(r) > k and str(r[k]) == str(row.get(key)):
            _call(_sheets().values().update(spreadsheetId=sheet_id(), range=f"'{tab}'!A{i}",
                                            valueInputOption="RAW", body={"values": values}))
            return
    _call(_sheets().values().append(spreadsheetId=sheet_id(), range=f"'{tab}'!A1", valueInputOption="RAW",
                                    insertDataOption="INSERT_ROWS", body={"values": values}))


def test_connection() -> str:
    meta = _call(_sheets().get(spreadsheetId=sheet_id(), fields="properties.title"))
    return meta.get("properties", {}).get("title", "your sheet")


def _parse(v):
    if v in ("", None):
        return None
    if isinstance(v, (int, float)):
        return v
    s = str(v).replace(",", "")
    try:
        return int(s)
    except ValueError:
        try:
            return float(s)
        except ValueError:
            return v


def _check_ours(tab: str, current_header: list, header: list[str]) -> None:
    """Never overwrite a tab that holds someone else's data. Our tabs start with the same first column and only
    ever gain columns; anything else means the sheet already has a tab with this name for another purpose."""
    current = [str(c) for c in current_header if str(c).strip()]
    if current and (current[0] != header[0] or not set(current) <= set(header)):
        raise SheetsError(f"The sheet already has a '{tab}' tab with other data, so the app won't overwrite it. "
                          "Use a new, empty Google Sheet just for the app (update DATA_SHEET_URL).")


def replace_rows(tab: str, header: list[str], rows: list[dict]) -> None:
    """Overwrite a whole tab (used when rows are deleted)."""
    try:
        current = _call(_sheets().values().get(spreadsheetId=sheet_id(), range=f"'{tab}'!A1:ZZ1")).get("values", [[]])
    except SheetsError:
        current = [[]]
    _check_ours(tab, current[0] if current else [], header)
    _ensure_tab(tab, header)
    _call(_sheets().values().clear(spreadsheetId=sheet_id(), range=f"'{tab}'!A2:ZZ"))
    if rows:
        values = [["" if r.get(c) is None else r.get(c) for c in header] for r in rows]
        _call(_sheets().values().update(spreadsheetId=sheet_id(), range=f"'{tab}'!A2",
                                        valueInputOption="RAW", body={"values": values}))
