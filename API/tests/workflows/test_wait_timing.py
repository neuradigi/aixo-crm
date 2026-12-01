"""workflow-sequences Step 5 — Wait modes and local-time maths (pure)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.app.core.workflows import wait_timing
from src.app.core.workflows.local_time import at_local, zone
from src.app.core.workflows.wait_timing import InvalidWaitConfig, check, resume_at

IST = ZoneInfo("Asia/Kolkata")
NY = ZoneInfo("America/New_York")


def _ist(y, mo, d, h, mi) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=IST).astimezone(UTC)


def _days_at(days: int, at: str, **extra) -> dict:
    return {"mode": "days_at_time", "days": days, "at_time": at, **extra}


def test_days_at_time_counts_calendar_days_in_org_time():
    # Sent 15:00 Tue 1 Dec; "1 day, at 10:00" → Wed 2 Dec 10:00 IST.
    got = resume_at(_days_at(1, "10:00"), now=_ist(2026, 12, 1, 15, 0), tz=IST, spread_minutes=0)
    assert got == _ist(2026, 12, 2, 10, 0)


def test_days_at_time_already_past_today_rolls_to_tomorrow():
    got = resume_at(_days_at(0, "10:00"), now=_ist(2026, 12, 1, 11, 0), tz=IST, spread_minutes=0)
    assert got == _ist(2026, 12, 2, 10, 0)


def test_days_at_time_rolls_to_next_allowed_weekday():
    # Thu 3 Dec + 2 days = Sat 5 Dec → weekdays only → Mon 7 Dec.
    cfg = _days_at(2, "10:00", weekdays=[1, 2, 3, 4, 5])
    got = resume_at(cfg, now=_ist(2026, 12, 3, 9, 0), tz=IST, spread_minutes=0)
    assert got == _ist(2026, 12, 7, 10, 0)


def test_days_at_time_applies_the_run_offset():
    got = resume_at(_days_at(1, "10:00"), now=_ist(2026, 12, 1, 15, 0), tz=IST, spread_minutes=37)
    assert got == _ist(2026, 12, 2, 10, 0) + timedelta(minutes=37 % wait_timing.SPREAD_MINUTES)


def test_until_in_the_future_and_in_the_past():
    cfg = {"mode": "until", "until_local": "2026-12-25T10:00"}
    now = _ist(2026, 12, 1, 9, 0)
    assert resume_at(cfg, now=now, tz=IST, spread_minutes=5) == _ist(2026, 12, 25, 10, 0)
    later = _ist(2026, 12, 26, 9, 0)
    assert resume_at(cfg, now=later, tz=IST, spread_minutes=5) == later


def test_dst_gap_moves_forward_and_overlap_takes_first():
    # 2026-03-08 02:30 doesn't exist in New York (02:00 → 03:00).
    assert at_local(date(2026, 3, 8), time(2, 30), NY) == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    # 2026-11-01 01:30 happens twice; first is EDT (UTC-4).
    assert at_local(date(2026, 11, 1), time(1, 30), NY) == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)


def test_invalid_or_missing_zone_falls_back_to_utc():
    assert zone("Not/AZone") is UTC
    assert zone(None) is UTC
    assert zone("Asia/Kolkata") == IST


@pytest.mark.parametrize(
    "cfg",
    [
        {"mode": "weekly"},
        _days_at(31, "10:00"),
        _days_at(1, "25:00"),
        _days_at(1, "9:00"),
        _days_at(1, "10:00", weekdays=[]),
        _days_at(1, "10:00", weekdays=[8]),
        _days_at(1, "10:00", weekdays=[1, 1]),
        {"mode": "until", "until_local": "2026-02-30T10:00"},
        {"mode": "until", "until_local": "2026-12-25 10:00"},
        {"mode": "until", "until_local": "2028-12-25T10:00"},
    ],
)
@pytest.mark.parametrize("complete", [False, True])
def test_malformed_settings_rejected_in_both_tiers(cfg, complete):
    with pytest.raises(InvalidWaitConfig):
        check(cfg, complete=complete, today=date(2026, 12, 1))


def test_missing_values_allowed_in_draft_only():
    for cfg in ({"mode": "days_at_time"}, {"mode": "until"}):
        check(cfg, complete=False, today=date(2026, 12, 1))
        with pytest.raises(InvalidWaitConfig):
            check(cfg, complete=True, today=date(2026, 12, 1))


def test_past_until_is_allowed():
    check(
        {"mode": "until", "until_local": "2026-01-01T10:00"},
        complete=True,
        today=date(2026, 12, 1),
    )
