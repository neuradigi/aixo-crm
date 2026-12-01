"""Wait step timing modes (``tasks/workflow-sequences`` Step 5).

A delay Wait's ``config.mode`` (absent = ``duration``):

  * ``duration``     — ``delay_seconds`` after arriving (the engine's
    original behaviour).
  * ``days_at_time`` — ``days`` (0-30) calendar days later at ``at_time``
    (``HH:MM``) in the org's timezone; if that moment has passed, the
    next day. Optional ``weekdays`` (ISO 1 = Mon … 7 = Sun) moves it to
    the next allowed day. Each run gets a 0-14 minute offset so a
    sequence's 10:00 sends aren't one burst.
  * ``until``        — ``until_local`` (``YYYY-MM-DDTHH:MM``) in the
    org's timezone; already passed → continue immediately.

:func:`check` is shared by the graph validator (with ``complete=False``
for drafts) and :func:`resume_at` (the engine), so a config the
validator accepts is one the engine can run. Pure: no DB.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from src.app.core.workflows.local_time import at_local

MODE_DURATION = "duration"
MODE_DAYS_AT_TIME = "days_at_time"
MODE_UNTIL = "until"
MODES = frozenset({MODE_DURATION, MODE_DAYS_AT_TIME, MODE_UNTIL})

MAX_DAYS = 30
#: A fixed date further ahead than this is almost certainly a typo.
MAX_UNTIL_AHEAD = timedelta(days=365)
#: Runs released at the same wall-clock time are spread over this many minutes.
SPREAD_MINUTES = 15

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_LOCAL_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T([01]\d|2[0-3]):[0-5]\d$")


class InvalidWaitConfig(ValueError):
    """A Wait's timing settings are missing or malformed. The message is
    shown to the user ("... must be ...")."""


def mode_of(config: dict[str, Any]) -> str:
    mode = config.get("mode") or MODE_DURATION
    if mode not in MODES:
        raise InvalidWaitConfig(f"has an unknown wait mode '{mode}'")
    return mode


def _days(config: dict[str, Any], *, complete: bool) -> int | None:
    value = config.get("days")
    if value is None:
        if complete:
            raise InvalidWaitConfig("needs the number of days to wait")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_DAYS:
        raise InvalidWaitConfig(f"days must be a whole number from 0 to {MAX_DAYS}")
    return value


def _at_time(config: dict[str, Any], *, complete: bool) -> time | None:
    value = config.get("at_time")
    if value is None:
        if complete:
            raise InvalidWaitConfig("needs the time of day to send at")
        return None
    match = _HHMM.match(value) if isinstance(value, str) else None
    if match is None:
        raise InvalidWaitConfig("time of day must be HH:MM (24-hour)")
    return time(int(match.group(1)), int(match.group(2)))


def _weekdays(config: dict[str, Any]) -> frozenset[int] | None:
    value = config.get("weekdays")
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or not value
        or len(set(value)) != len(value)
        or any(isinstance(d, bool) or not isinstance(d, int) or not 1 <= d <= 7 for d in value)
    ):
        raise InvalidWaitConfig("weekdays must be a list of distinct days 1 (Mon) to 7 (Sun)")
    return frozenset(value)


def _until(config: dict[str, Any], *, complete: bool) -> datetime | None:
    value = config.get("until_local")
    if value is None:
        if complete:
            raise InvalidWaitConfig("needs the date and time to wait until")
        return None
    if not isinstance(value, str) or not _LOCAL_DATETIME.match(value):
        raise InvalidWaitConfig("date must be YYYY-MM-DDTHH:MM")
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise InvalidWaitConfig("date is not a real calendar date") from exc


def check(config: dict[str, Any], *, complete: bool, today: date) -> None:
    """Validate a non-``duration`` Wait's settings. ``complete=False``
    (draft) lets values be missing; malformed values always fail. An
    ``until`` more than a year after ``today`` is refused; one in the
    past is allowed (the run just continues)."""
    mode = mode_of(config)
    if mode == MODE_DAYS_AT_TIME:
        _days(config, complete=complete)
        _at_time(config, complete=complete)
        _weekdays(config)
    elif mode == MODE_UNTIL:
        until = _until(config, complete=complete)
        if until is not None and until.date() > today + MAX_UNTIL_AHEAD:
            raise InvalidWaitConfig("date must be within a year")


def resume_at(
    config: dict[str, Any], *, now: datetime, tz: tzinfo, spread_minutes: int
) -> datetime:
    """When a run parked on this (non-``duration``) Wait continues, as a
    UTC instant. ``spread_minutes`` is the run's own offset
    (0 … :data:`SPREAD_MINUTES` - 1), applied to ``days_at_time``."""
    mode = mode_of(config)
    if mode == MODE_DAYS_AT_TIME:
        days = _days(config, complete=True) or 0
        at = _at_time(config, complete=True) or time()
        weekdays = _weekdays(config)
        day = now.astimezone(tz).date() + timedelta(days=days)
        if at_local(day, at, tz) <= now:
            day += timedelta(days=1)
        if weekdays:
            for _ in range(7):
                if day.isoweekday() in weekdays:
                    break
                day += timedelta(days=1)
        return at_local(day, at, tz) + timedelta(minutes=spread_minutes % SPREAD_MINUTES)
    if mode == MODE_UNTIL:
        until = _until(config, complete=True) or now.replace(tzinfo=None)
        return max(at_local(until.date(), until.time(), tz), now)
    raise InvalidWaitConfig("duration waits are timed by delay_seconds")


__all__ = [
    "MAX_DAYS",
    "MODES",
    "MODE_DAYS_AT_TIME",
    "MODE_DURATION",
    "MODE_UNTIL",
    "SPREAD_MINUTES",
    "InvalidWaitConfig",
    "check",
    "mode_of",
    "resume_at",
]
