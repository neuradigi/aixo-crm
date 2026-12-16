"""An appointment's time in a WhatsApp step reads like a person wrote it,
in the company's timezone — never the raw ISO timestamp."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from src.app.core.workflows.actions.send import _appointment_when


def test_scheduled_at_reads_in_the_company_timezone():
    when = _appointment_when(
        {"scheduled_at": "2026-12-17T05:30:00+00:00"}, ZoneInfo("Asia/Kolkata")
    )
    assert when == {
        "date": "Thu, 17 Dec 2026",
        "time": "11:00 AM",
        "scheduled_at": "Thu, 17 Dec 2026, 11:00 AM",
    }


def test_unreadable_time_leaves_the_appointment_alone():
    assert _appointment_when({"scheduled_at": None}, ZoneInfo("UTC")) == {}
