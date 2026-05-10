"""Local timezone for day-bucketed views.

Storage timestamps are always UTC ms; this module controls how we *bucket*
them into days and months for display (calendar, /today, /stats periods).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


LOCAL_TZ = timezone(timedelta(hours=7), name="WIB")


def now_local() -> datetime:
    return datetime.now(LOCAL_TZ)


def from_ms(ts_ms: int) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000, tz=LOCAL_TZ)
