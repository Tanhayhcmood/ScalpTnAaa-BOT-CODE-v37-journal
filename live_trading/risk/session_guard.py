"""Weekend / age protections for open positions (pure helpers, UTC)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Union


def friday_flatten_due(now_utc: datetime, flatten_hour: int) -> bool:
    """True on Friday at/after ``flatten_hour`` UTC. 24 (or more) disables it.

    Gold closes for the weekend on Friday evening; a position left open can
    gap past its stop. Saturday/Sunday are included so a position that
    survived a missed Friday check is still closed once the bot sees it.
    """
    try:
        hour = int(flatten_hour)
    except (TypeError, ValueError):
        return False
    if hour >= 24:
        return False
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    now_utc = now_utc.astimezone(timezone.utc)
    wd = now_utc.weekday()
    # Sunday counts only until the weekly reopen (~22:00 UTC); afterwards a fresh
    # week starts and a new position must not be flattened on the next tick.
    return (
        (wd == 4 and now_utc.hour >= hour)
        or wd == 5
        or (wd == 6 and now_utc.hour < 22)
    )


def daily_flatten_due(now_utc: datetime, flatten_minute_of_day: int) -> bool:
    """True from ``flatten_minute_of_day`` (UTC minutes after 00:00) until midnight on weekdays.

    Used to close the day's positions before the broker rollover (about 21:00-22:00 UTC), where
    spreads widen and a held stop can be hit by the spike. 1440 or more disables it. Weekend
    handling stays with ``friday_flatten_due``.
    """
    try:
        minute = int(flatten_minute_of_day)
    except (TypeError, ValueError):
        return False
    if minute >= 1440 or minute < 0:
        return False
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    now_utc = now_utc.astimezone(timezone.utc)
    if now_utc.weekday() > 4:
        return False
    return now_utc.hour * 60 + now_utc.minute >= minute


def position_age_minutes(
    opened_at: Optional[Union[datetime, str]], now_utc: datetime
) -> Optional[float]:
    if opened_at is None or opened_at == "":
        return None
    try:
        if isinstance(opened_at, datetime):
            t = opened_at
        else:
            t = datetime.fromisoformat(str(opened_at).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        return max(0.0, (now_utc - t.astimezone(timezone.utc)).total_seconds() / 60.0)
    except (TypeError, ValueError, OverflowError):
        return None


def max_age_due(age_minutes: Optional[float], max_age_minutes: int) -> bool:
    """0 (or negative) disables the age cap."""
    return (
        max_age_minutes > 0
        and age_minutes is not None
        and age_minutes >= max_age_minutes
    )
