"""Wall-clock times in an org's timezone — one DST-safe place.

Used by Wait steps that send "at 10:00" and by the quiet-hours defer
(``tasks/workflow-sequences`` Step 5). Pure: no DB.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)


def zone(name: str | None) -> tzinfo:
    """The IANA zone ``name``; UTC (logged) when it is empty or invalid,
    so one bad setting can't stop an org's workflows."""
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("workflows.local_time bad_timezone tz=%r — using UTC", name)
    return UTC


def at_local(day: date, at: time, tz: tzinfo) -> datetime:
    """``day`` at wall-clock ``at`` in ``tz``, as a UTC instant.

    A time skipped by a DST jump lands that much later (02:30 in a
    02:00→03:00 gap → 03:30); a time that happens twice resolves to the
    first occurrence. Both follow from ``fold=0`` (PEP 495)."""
    return datetime.combine(day, at, tzinfo=tz).astimezone(UTC)


__all__ = ["at_local", "zone"]
