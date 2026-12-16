"""The appointment reminder bell shows the time in the company's
timezone — the time the team actually meets the customer, not UTC."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from src.app.core.appointments.tasks import _reminder_body


def test_reminder_body_reads_in_the_company_timezone():
    appt = SimpleNamespace(
        scheduled_at=datetime(2026, 12, 16, 11, 47, tzinfo=UTC), location="Green Heights"
    )
    contact = SimpleNamespace(full_name="Asha Mehta")

    body = _reminder_body(appt, contact, ZoneInfo("Asia/Kolkata"))

    assert body == "Wed Dec 16, 05:17 PM with Asha Mehta at Green Heights"
