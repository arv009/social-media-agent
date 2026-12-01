"""Your local time. Streamlit Cloud runs on UTC, so set APP_TIMEZONE (e.g. Asia/Manila)."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo


def local_tz():
    name = os.getenv("APP_TIMEZONE")
    return ZoneInfo(name) if name else datetime.now().astimezone().tzinfo


def now_local() -> datetime:
    return datetime.now(local_tz())


def tz_name() -> str:
    return os.getenv("APP_TIMEZONE") or str(now_local().tzname())


def parse_local(value: str) -> datetime:
    """ISO time string -> timezone-aware datetime (naive strings are taken as your local time)."""
    t = datetime.fromisoformat(value)
    return t if t.tzinfo else t.replace(tzinfo=local_tz())
