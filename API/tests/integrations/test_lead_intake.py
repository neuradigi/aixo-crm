"""lead-tag-nurture Step 1 — shared ad-form intake + Meta ad details.

Pure-unit, monkeypatched like ``tests/test_meta_webhook.py``: no DB.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from src.app.core.integrations import lead_intake as intake_module
from src.app.core.integrations.lead_intake import apply_mapping
from src.app.core.integrations.meta import tasks as meta_tasks
from src.app.core.integrations.models import IntegrationProvider, IntegrationSubscription
from src.app.core.leads.ingest import IngestResult
from src.app.core.leads.models import LeadSource

_ORG_ID = uuid.uuid4()
_INTEGRATION_ID = uuid.uuid4()


def _subscription(
    mapping: dict[str, str], stage: str | None = None, tag_rules: dict | None = None
) -> IntegrationSubscription:
    return IntegrationSubscription(
        id=uuid.uuid4(),
        org_id=_ORG_ID,
        integration_id=_INTEGRATION_ID,
        external_form_id="F-1",
        field_mapping=mapping,
        enabled=True,
        pipeline_stage=stage,
        tag_rules=tag_rules or {},
    )


# --- apply_mapping -------------------------------------------------------


def test_custom_fields_go_only_to_the_entity_that_defines_them():
    intake = apply_mapping(
        {"city": "custom_data.city", "service": "custom_data.service", "both": "custom_data.both"},
        {"city": "Pune", "service": "SEO", "both": "x"},
        contact_custom_keys={"city", "both"},
        lead_custom_keys={"service", "both"},
    )
    assert intake.contact_custom == {"city": "Pune", "both": "x"}
    assert intake.lead_custom == {"service": "SEO", "both": "x"}
    assert intake.unmapped == {}


def test_unknown_custom_key_is_kept_not_raised():
    intake = apply_mapping(
        {"q": "custom_data.gone"},
        {"q": "hello"},
        contact_custom_keys=set(),
        lead_custom_keys=set(),
    )
    assert intake.contact_custom == {} and intake.lead_custom == {}
    assert intake.unmapped == {"q": "hello"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("₹1,50,000", Decimal("150000")), ("abc", None), ("-5", None), ("1e15", None)],
)
def test_budget_parses_or_lands_in_unmapped(raw, expected):
    intake = apply_mapping(
        {"b": "lead.budget"}, {"b": raw}, contact_custom_keys=set(), lead_custom_keys=set()
    )
    assert intake.budget == expected
    assert ("b" in intake.unmapped) is (expected is None)


def test_close_date_parses_iso_and_keeps_bad_input():
    good = apply_mapping(
        {"d": "lead.expected_close_date"},
        {"d": "2026-12-31"},
        contact_custom_keys=set(),
        lead_custom_keys=set(),
    )
    bad = apply_mapping(
        {"d": "lead.expected_close_date"},
        {"d": "next month"},
        contact_custom_keys=set(),
        lead_custom_keys=set(),
    )
    assert good.expected_close_date == date(2026, 12, 31)
    assert bad.expected_close_date is None and bad.unmapped == {"d": "next month"}


# --- ingest_mapped_lead --------------------------------------------------


@pytest.fixture
def intake_env(monkeypatch):
    """Stub every collaborator; returns what each one received."""
    seen: dict[str, Any] = {"notes": []}

    async def _keys(*_a, **_k):
        return set(), {"service"}

    async def _pipeline(*_a, **_k):
        stages = [
            SimpleNamespace(key="new", name="New"),
            SimpleNamespace(key="qualified", name="Qualified"),
        ]
        return SimpleNamespace(stages=stages)

    async def _no_contact(*_a, **kwargs):
        seen["dedup"] = kwargs
        return None

    async def _create_contact(*_a, **kwargs):
        seen["contact"] = kwargs["payload"]
        return MagicMock(id=uuid.uuid4())

    async def _ingest(*_a, **kwargs):
        seen["lead"] = kwargs["lead_payload"]
        seen["strict_tags"] = kwargs["strict_tags"]
        return IngestResult(
            action="created",
            lead_id=uuid.uuid4(),
            contact_id=kwargs["contact_id"],
            assignee_id=None,
        )

    async def _log(**kwargs):
        seen["notes"].append(kwargs)

    monkeypatch.setattr(intake_module, "_load_custom_field_keys", _keys)
    monkeypatch.setattr(intake_module, "get_pipeline_by_key", _pipeline)
    monkeypatch.setattr(intake_module, "find_existing_contact", _no_contact)
    monkeypatch.setattr(intake_module, "create_contact", _create_contact)
    monkeypatch.setattr(intake_module, "ingest_lead", _ingest)
    monkeypatch.setattr(intake_module, "activities_log", _log)
    return seen


async def _ingest_answers(mapping, answers, *, stage=None, tag_rules=None):
    return await intake_module.ingest_mapped_lead(
        object(),
        org_id=_ORG_ID,
        subscription=_subscription(mapping, stage, tag_rules),
        answers={key: [value] for key, value in answers.items()},
        source=LeadSource.meta_ads,
        attribution={"external_lead_id": "L-1"},
        fallback_label="Meta Ads lead",
    )


@pytest.mark.asyncio
async def test_standard_targets_land_on_contact_and_lead(intake_env):
    await _ingest_answers(
        {
            "name": "contact.full_name",
            "budget": "lead.budget",
            "close": "lead.expected_close_date",
            "where": "contact.source",
            "note": "contact.notes",
            "service": "custom_data.service",
        },
        {
            "name": "Asha",
            "budget": "50000",
            "close": "2027-01-15",
            "where": "Instagram story",
            "note": "Call after 6",
            "service": "SEO",
        },
    )
    lead = intake_env["lead"]
    assert lead.budget == Decimal("50000")
    assert lead.expected_close_date == date(2027, 1, 15)
    assert lead.custom_data == {"service": "SEO"}
    assert intake_env["contact"].source == "Instagram story"
    assert intake_env["contact"].custom_data == {}
    assert intake_env["notes"][0]["payload"] == {"text": "Call after 6", "source": "meta_ads"}


@pytest.mark.asyncio
async def test_mapped_stage_resolves_by_name_and_wins_over_form_default(intake_env):
    await _ingest_answers({"s": "lead.pipeline_stage"}, {"s": "QUALIFIED"}, stage="new")
    assert intake_env["lead"].pipeline_stage == "qualified"


@pytest.mark.asyncio
async def test_unknown_stage_keeps_form_default_and_is_recorded(intake_env):
    await _ingest_answers({"s": "lead.pipeline_stage"}, {"s": "hot"}, stage="new")
    lead = intake_env["lead"]
    assert lead.pipeline_stage == "new"
    assert lead.attribution["unmapped"] == {"lead.pipeline_stage": "hot"}
    assert lead.attribution["external_lead_id"] == "L-1"


@pytest.mark.asyncio
async def test_invalid_email_is_dropped_and_contact_labelled_by_phone(intake_env):
    await _ingest_answers(
        {"e": "contact.email", "p": "contact.phone"},
        {"e": "not-an-email", "p": "+919876543210"},
    )
    contact = intake_env["contact"]
    assert contact.email is None
    assert contact.phone == "+919876543210"
    assert contact.full_name == "+919876543210"
    assert intake_env["dedup"]["email"] is None
    assert intake_env["lead"].attribution["unmapped"] == {"contact.email": "not-an-email"}


# --- Meta worker ---------------------------------------------------------


class _Response:
    def __init__(self, status_code: int, body: Any) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> Any:
        return self._body


class _SequenceClient:
    """Returns the queued responses in order, recording each request."""

    def __init__(self, *responses: _Response) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def get(self, url, *, params=None):
        self.calls.append({"url": url, "params": params})
        return self._responses.pop(0)


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None


@pytest.fixture
def meta_env(monkeypatch):
    seen: dict[str, Any] = {}

    async def _mapping(*_a, **_k):
        return (_ORG_ID, _INTEGRATION_ID, "page-tok")

    async def _sub(*_a, **_k):
        return _subscription({"full_name": "contact.full_name"})

    async def _no_lead(*_a, **_k):
        return None

    async def _ingest(*_a, **kwargs):
        seen["ingest"] = kwargs
        return IngestResult(
            action="created", lead_id=uuid.uuid4(), contact_id=uuid.uuid4(), assignee_id=None
        )

    async def _dlq(*_a, **kwargs):
        seen["dlq"] = kwargs

    async def _audit(*_a, **_k):
        return None

    monkeypatch.setattr(meta_tasks, "META_GRAPH_API_VERSION", "v19.0")
    monkeypatch.setattr(meta_tasks, "_load_page_token_unscoped", _mapping)
    monkeypatch.setattr(meta_tasks, "find_subscription", _sub)
    monkeypatch.setattr(meta_tasks, "_find_lead_by_external_id", _no_lead)
    monkeypatch.setattr(meta_tasks, "ingest_mapped_lead", _ingest)
    monkeypatch.setattr(meta_tasks, "_record_dlq", _dlq)
    monkeypatch.setattr(meta_tasks.audit, "log", _audit)
    monkeypatch.setattr(meta_tasks, "async_session", lambda: _Session())
    return seen


_PAYLOAD = {
    "leadgen_id": "L-1",
    "form_id": "F-1",
    "page_id": "page-1",
    "ad_id": "ad-1",
    "adset_id": "set-1",
}
_FIELD_DATA = [{"name": "full_name", "values": ["Rahul"]}]


@pytest.mark.asyncio
async def test_meta_stores_ad_names_from_graph(meta_env):
    client = _SequenceClient(
        _Response(
            200,
            {
                "field_data": _FIELD_DATA,
                "ad_id": "ad-1",
                "ad_name": "Web dev ad",
                "adset_id": "set-1",
                "adset_name": "Pune 25-40",
                "campaign_id": "camp-9",
                "campaign_name": "Website Development Campaign",
                "is_organic": False,
            },
        )
    )
    result = await meta_tasks.process_meta_lead_async(payload=_PAYLOAD, http_client=client)
    assert result["status"] == "created"
    assert "campaign_name" in client.calls[0]["params"]["fields"]
    attr = meta_env["ingest"]["attribution"]
    assert attr["campaign_id"] == "camp-9"
    assert attr["campaign_name"] == "Website Development Campaign"
    assert attr["adset_id"] == "set-1"
    assert attr["adset_name"] == "Pune 25-40"
    assert attr["is_organic"] is False
    assert meta_env["ingest"]["answers"] == {"full_name": ["Rahul"]}


@pytest.mark.asyncio
async def test_meta_permission_error_retries_without_ad_fields(meta_env):
    client = _SequenceClient(
        _Response(400, {"error": {"code": 200, "message": "Requires ads_management"}}),
        _Response(200, {"field_data": _FIELD_DATA}),
    )
    result = await meta_tasks.process_meta_lead_async(payload=_PAYLOAD, http_client=client)
    assert result["status"] == "created"
    assert client.calls[1]["params"]["fields"] == "id,created_time,field_data"
    attr = meta_env["ingest"]["attribution"]
    # Ad set id still known from the webhook's adgroup_id; campaign is not.
    assert attr["adset_id"] == "set-1"
    assert "campaign_id" not in attr


@pytest.mark.asyncio
async def test_meta_create_failure_goes_to_dlq(meta_env, monkeypatch):
    async def _boom(*_a, **_k):
        raise HTTPException(status_code=422, detail="custom_data invalid")

    monkeypatch.setattr(meta_tasks, "ingest_mapped_lead", _boom)
    client = _SequenceClient(_Response(200, {"field_data": _FIELD_DATA}))
    result = await meta_tasks.process_meta_lead_async(payload=_PAYLOAD, http_client=client)
    assert result == {"status": "dlq", "reason": "create_failed"}
    assert meta_env["dlq"]["provider"] == IntegrationProvider.meta_ads
    assert meta_env["dlq"]["error_message"] == "lead create failed: custom_data invalid"


def test_ai_assistant_lead_source_exists():
    assert LeadSource("ai_assistant") is LeadSource.ai_assistant


@pytest.mark.asyncio
async def test_form_tag_rules_tag_the_lead_leniently(intake_env, monkeypatch):
    async def _known(_session, *, org_id):
        return [("Website Development", 2)]

    monkeypatch.setattr(intake_module.tag_rules.contacts_service, "list_contact_tags", _known)
    rules = {
        "fixed": ["Meta Campaign"],
        "answers": [
            {
                "question_key": "service",
                "mode": "choice",
                "choices": [{"answer": "Website", "tags": ["website development"]}],
            }
        ],
    }
    await _ingest_answers(
        {"name": "contact.full_name"}, {"name": "Rahul", "service": "Website"}, tag_rules=rules
    )
    assert intake_env["lead"].contact_tags == ["Meta Campaign", "Website Development"]
    assert intake_env["strict_tags"] is False


@pytest.mark.asyncio
async def test_form_without_tag_rules_sends_no_tags(intake_env):
    await _ingest_answers({"name": "contact.full_name"}, {"name": "Rahul"})
    assert intake_env["lead"].contact_tags is None
