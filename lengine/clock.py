"""The learner's own clock zone, for "today" in 今日复习.

The container runs on UTC, so converting with no zone given (the server's zone) put the end of a Vancouver day at 4 or 5 PM:
the daily review limit started over in the afternoon, and a record or a concept answered at 3 PM and again at 5 PM
was scheduled twice on the same day. Every page request carries the browser's getTimezoneOffset() in the
X-TZ-Offset header (web/src/api.ts); a middleware in api.py puts it here for the length of the request, and the
review code turns a moment into the learner's local time with `local()`. Without the header (an old page still
open, a test, the edge snapshot taken before the container sleeps) the server's own zone is used, as before.

tests/test_learner_day.py fails when a conversion without a zone is written anywhere else in lengine/.
"""
from __future__ import annotations

import contextvars
from datetime import datetime, timedelta, timezone, tzinfo

HEADER = "x-tz-offset"
# getTimezoneOffset() in minutes: UTC minus local time, from -840 (UTC+14) to 720 (UTC-12)
_offset: contextvars.ContextVar[int | None] = contextvars.ContextVar("tz_offset_min", default=None)


def parse_offset(value) -> int | None:
    """The header's value as minutes, or None when it is missing or not a real offset."""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n if -840 <= n <= 720 else None


def set_offset(value) -> contextvars.Token:
    return _offset.set(parse_offset(value))


def reset(token: contextvars.Token) -> None:
    _offset.reset(token)


def learner_zone() -> tzinfo:
    off = _offset.get()
    if off is None:
        return datetime.now().astimezone().tzinfo   # the server's zone: the fallback, as before
    return timezone(timedelta(minutes=-off))


def local(dt: datetime) -> datetime:
    """dt in the learner's zone (a naive dt is taken as UTC, as the database stores it)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(learner_zone())
