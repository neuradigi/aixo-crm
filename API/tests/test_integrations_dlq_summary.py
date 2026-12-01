"""Failed lead imports (DLQ) — lead summary + plain-language reason.

Pure-unit: `integrations.utils.dlq_lead_summary` / `dlq_reason` and the
`IntegrationDLQRead` computed fields that expose them to the Settings
table. The reason cases use the exact `error_message` strings the
Google / Meta ingest workers write, so a reworded worker message that
would silently fall through to the generic reason fails here.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from src.app.core.integrations.schemas import IntegrationDLQRead
from src.app.core.integrations.utils import dlq_lead_summary, dlq_reason

_GENERIC = dlq_reason("google_ads", "boom")


def _google_payload(columns: list[dict]) -> dict:
    return {
        "lead_id": "L-1",
        "form_id": 42,
        "is_test": True,
        "user_column_data": columns,
    }


class TestGoogleLeadSummary:
    def test_reads_contact_columns_by_id(self):
        summary = dlq_lead_summary(
            "google_ads",
            _google_payload(
                [
                    {"column_id": "FULL_NAME", "string_value": " Asha Rao "},
                    {"column_id": "EMAIL", "string_value": "asha@example.com"},
                    {"column_id": "PHONE_NUMBER", "string_value": "+919800000000"},
                ]
            ),
        )
        assert summary == {
            "name": "Asha Rao",
            "email": "asha@example.com",
            "phone": "+919800000000",
            "external_lead_id": "L-1",
            "external_form_id": "42",
            "is_test": True,
        }

    def test_falls_back_to_column_name_and_first_last(self):
        summary = dlq_lead_summary(
            "google_ads",
            _google_payload(
                [
                    {"column_name": "First Name", "string_value": "Asha"},
                    {"column_name": "Last Name", "string_value": "Rao"},
                    {"column_name": "User Email", "string_value": "asha@example.com"},
                    {"column_name": "User Phone", "string_value": ""},
                ]
            ),
        )
        assert summary["name"] == "Asha Rao"
        assert summary["email"] == "asha@example.com"
        assert summary["phone"] is None

    def test_empty_payload(self):
        summary = dlq_lead_summary("google_ads", {})
        assert summary == {
            "name": None,
            "email": None,
            "phone": None,
            "external_lead_id": None,
            "external_form_id": None,
            "is_test": False,
        }


class TestMetaLeadSummary:
    def test_ids_only(self):
        summary = dlq_lead_summary(
            "meta_ads", {"leadgen_id": 123, "form_id": "F-9", "page_id": "P-1"}
        )
        assert summary == {
            "name": None,
            "email": None,
            "phone": None,
            "external_lead_id": "123",
            "external_form_id": "F-9",
            "is_test": False,
        }


class TestReason:
    def test_unsubscribed_form(self):
        reason = dlq_reason("google_ads", "no enabled subscription for form 42")
        assert "isn't subscribed" in reason
        assert "Google Ads" in reason

    def test_disconnected_integration(self):
        for msg in ("integration row not found", "integration status=disconnected (not connected)"):
            assert "wasn't connected" in dlq_reason("google_ads", msg)

    def test_meta_page_not_subscribed(self):
        msg = "no cached Page token for page_id=P-1 — subscribe the Page or check unsubscribe race."
        assert "Facebook Page" in dlq_reason("meta_ads", msg)

    def test_meta_fetch_failed(self):
        assert "Meta didn't return" in dlq_reason(
            "meta_ads", "failed to fetch leadgen 123 from Meta"
        )

    def test_incomplete_payload(self):
        for msg in (
            "payload missing form_id",
            "payload missing page_id or leadgen_id (page_id=None, leadgen_id=None)",
        ):
            assert "incomplete lead data" in dlq_reason("meta_ads", msg)

    def test_unknown_message_is_generic(self):
        assert _GENERIC.startswith("Something went wrong")


class TestDLQReadSchema:
    def test_exposes_lead_and_reason(self):
        row = IntegrationDLQRead.model_validate(
            {
                "id": uuid.uuid4(),
                "org_id": uuid.uuid4(),
                "integration_id": uuid.uuid4(),
                "provider": "google_ads",
                "payload": _google_payload(
                    [{"column_id": "FULL_NAME", "string_value": "Asha Rao"}]
                ),
                "error_message": "no enabled subscription for form 42",
                "retries_attempted": 0,
                "created_at": datetime.now(UTC),
                "replayed_at": None,
                "replayed_by": None,
            }
        )
        dumped = row.model_dump(mode="json")
        assert dumped["lead"]["name"] == "Asha Rao"
        assert dumped["lead"]["is_test"] is True
        assert "isn't subscribed" in dumped["reason"]
