"""Only completed ASX sessions may create signals.

Scheduled jobs often start hours late. Between the open and the closing auction the
provider returns a part-day bar for "today"; treating it as a close creates false
falls and meaningless volume. Every price series passes through this module first.
"""
from __future__ import annotations

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import pandas as pd

SYDNEY = ZoneInfo("Australia/Sydney")
# Closing auction ends about 16:12 Sydney; allow for the provider's delayed feed.
SESSION_FINAL = time(16, 45)


def last_final_date(now: datetime | None = None) -> pd.Timestamp:
    """Latest calendar date whose bar, if one exists, is final."""
    current = (now or datetime.now(timezone.utc)).astimezone(SYDNEY)
    today = pd.Timestamp(current.date())
    return today if current.time() >= SESSION_FINAL else today - pd.Timedelta(days=1)


def session_dates(index) -> pd.DatetimeIndex:
    """Exchange session dates. Never convert zones first: that shifts the session day."""
    dates = pd.DatetimeIndex(pd.to_datetime(index))
    if dates.tz is not None:
        dates = dates.tz_localize(None)
    return dates.normalize()


def completed(history, now: datetime | None = None):
    """Drop part-day and future-dated bars from a Series or DataFrame."""
    if history is None or len(history) == 0:
        return history
    return history[session_dates(history.index) <= last_final_date(now)]
