"""Turn one ad-platform lead-form submission into a CRM contact + lead.

Shared by the Meta Lead Ads and Google Ads lead-form workers. Each
worker extracts its provider's answers into ``{question_key: [values]}``
(a checkbox question can have several); everything after that is common:

  1. :func:`apply_mapping` routes each answer through the subscription's
     field mapping onto the bulk-import target vocabulary
     (:mod:`src.app.core.leads.imports.targets`). Custom fields land only
     on the entity that defines them.
  2. :func:`ingest_mapped_lead` resolves the stage, finds or creates the
     contact, applies the form's tag rules (``leads.tag_rules``) and
     creates the lead through the shared ``ingest()`` path — the tags
     land before ``lead.created`` / ``lead.tagged`` fire.

A mapped value that cannot be used (unknown custom field, unparseable
budget or date, unknown stage, invalid phone / email) never fails the
lead: it is kept under ``attribution.unmapped`` so staff can still read
what the person typed.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.activities.models import ActivityType
from src.app.core.activities.service import log as activities_log
from src.app.core.contacts.schemas import ContactCreate
from src.app.core.contacts.service import create_contact
from src.app.core.custom_fields import data_access as custom_fields_da
from src.app.core.integrations.models import IntegrationSubscription
from src.app.core.leads import tag_rules
from src.app.core.leads.imports.dedup import find_existing_contact
from src.app.core.leads.imports.mapping_utils import (
    build_stage_lookup,
    coerce_date,
    coerce_decimal,
    split_custom_data,
)
from src.app.core.leads.ingest import IngestResult
from src.app.core.leads.ingest import ingest as ingest_lead
from src.app.core.leads.models import LeadSource
from src.app.core.leads.schemas import LeadCreate
from src.app.core.pipelines.service import get_pipeline_by_key

logger = logging.getLogger(__name__)

_LEADS_PIPELINE_KEY = "leads"
_UNMAPPED_MAX_KEYS = 20
_UNMAPPED_MAX_CHARS = 500
_FULL_NAME_MAX = 255
_CONTACT_SOURCE_MAX = 64
# `tbl_leads.budget` is Numeric(14, 2).
_BUDGET_LIMIT = Decimal(10) ** 12
_ERROR_MAX_CHARS = 500


@dataclass
class MappedIntake:
    """One submission after mapping. ``pipeline_stage`` is the raw
    mapped value; :func:`ingest_mapped_lead` resolves it."""

    full_name: str | None = None
    phone: str | None = None
    email: str | None = None
    contact_source: str | None = None
    contact_notes: str | None = None
    contact_custom: dict[str, Any] = field(default_factory=dict)
    lead_custom: dict[str, Any] = field(default_factory=dict)
    budget: Decimal | None = None
    expected_close_date: date | None = None
    pipeline_stage: str | None = None
    unmapped: dict[str, str] = field(default_factory=dict)

    def keep_unmapped(self, key: str, value: str) -> None:
        if key in self.unmapped or len(self.unmapped) < _UNMAPPED_MAX_KEYS:
            self.unmapped[key] = value[:_UNMAPPED_MAX_CHARS]


def apply_mapping(
    field_mapping: dict[str, str],
    answers: dict[str, str],
    *,
    contact_custom_keys: set[str],
    lead_custom_keys: set[str],
) -> MappedIntake:
    """Route ``answers`` through ``field_mapping`` (question → target).
    Answers without a mapping are ignored; mapped answers that can't be
    used go to ``unmapped``."""
    intake = MappedIntake()
    custom: dict[str, str] = {}
    for question, raw in answers.items():
        target = field_mapping.get(question)
        value = raw.strip() if isinstance(raw, str) else ""
        if not target or not value:
            continue
        if target == "contact.full_name":
            intake.full_name = value[:_FULL_NAME_MAX]
        elif target == "contact.phone":
            intake.phone = value
        elif target == "contact.email":
            intake.email = value
        elif target == "contact.source":
            intake.contact_source = value[:_CONTACT_SOURCE_MAX]
        elif target == "contact.notes":
            intake.contact_notes = value
        elif target == "lead.pipeline_stage":
            intake.pipeline_stage = value
        elif target == "lead.budget":
            intake.budget = _parse_budget(value)
            if intake.budget is None:
                intake.keep_unmapped(question, value)
        elif target == "lead.expected_close_date":
            try:
                intake.expected_close_date = coerce_date(value)
            except ValueError:
                intake.keep_unmapped(question, value)
        elif target.startswith("custom_data."):
            cf_key = target[len("custom_data.") :]
            if cf_key in contact_custom_keys or cf_key in lead_custom_keys:
                custom[target] = value
            else:
                intake.keep_unmapped(question, value)
        else:
            intake.keep_unmapped(question, value)
    intake.contact_custom, intake.lead_custom = split_custom_data(
        custom, contact_custom_keys, lead_custom_keys
    )
    return intake


def describe_error(exc: BaseException) -> str:
    """One short line for a DLQ row — FastAPI's ``detail`` when present."""
    detail = getattr(exc, "detail", None)
    text = detail if isinstance(detail, str) else (str(exc) or type(exc).__name__)
    return text[:_ERROR_MAX_CHARS]


async def ingest_mapped_lead(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    subscription: IntegrationSubscription,
    answers: dict[str, list[str]],
    source: LeadSource,
    attribution: dict[str, Any],
    fallback_label: str,
) -> IngestResult:
    """Map ``answers``, find or create the contact, and create the lead
    through ``ingest()`` (open-lead dedup + routing) with the tags the
    form's rules give. Field mapping reads each question's first value;
    tag rules read them all."""
    contact_keys, lead_keys = await _load_custom_field_keys(session, org_id)
    intake = apply_mapping(
        subscription.field_mapping or {},
        {key: values[0] for key, values in answers.items() if values},
        contact_custom_keys=contact_keys,
        lead_custom_keys=lead_keys,
    )
    contact_tags = await tag_rules.intake_tags(
        session,
        org_id=org_id,
        rules=tag_rules.parse_rules(subscription.tag_rules),
        answers=answers,
    )
    stage = await _resolve_stage(session, intake, default=subscription.pipeline_stage)
    contact_payload = _contact_payload(intake, default_source=source.value, label=fallback_label)

    contact_id = await find_existing_contact(
        session, org_id=org_id, phone=contact_payload.phone, email=contact_payload.email
    )
    if contact_id is None:
        contact = await create_contact(
            session, org_id=org_id, payload=contact_payload, require_all_required=False
        )
        contact_id = contact.id
        # Same rule as bulk import: notes land on the timeline of a new
        # contact only, so a repeat submission doesn't duplicate them.
        if intake.contact_notes:
            await activities_log(
                entity_type="contact",
                entity_id=contact_id,
                type=ActivityType.note,
                payload={"text": intake.contact_notes, "source": source.value},
                org_id=org_id,
            )

    if intake.unmapped:
        attribution = {**attribution, "unmapped": intake.unmapped}
    return await ingest_lead(
        session,
        org_id=org_id,
        source=source,
        contact_id=contact_id,
        lead_payload=LeadCreate(
            contact_id=contact_id,
            pipeline_stage=stage,
            budget=intake.budget,
            expected_close_date=intake.expected_close_date,
            custom_data=intake.lead_custom,
            source=source,
            attribution=attribution,
            contact_tags=contact_tags or None,
        ),
        # A person already at the tag cap keeps their tags; the lead is
        # still created.
        strict_tags=False,
    )


def _parse_budget(value: str) -> Decimal | None:
    try:
        budget = coerce_decimal(value)
    except (InvalidOperation, ValueError):
        return None
    if budget is None or not budget.is_finite() or budget < 0 or budget >= _BUDGET_LIMIT:
        return None
    return budget


async def _load_custom_field_keys(
    session: AsyncSession, org_id: uuid.UUID
) -> tuple[set[str], set[str]]:
    """(contact keys, lead keys) — hidden fields included, since a
    hidden field still accepts values."""
    rows = await custom_fields_da.list_fields_by_entities(
        session, entity_types=["contact", "lead"], include_hidden=True, org_id=org_id
    )
    contact_keys = {r.field_key for r in rows if r.entity_type == "contact"}
    lead_keys = {r.field_key for r in rows if r.entity_type == "lead"}
    return contact_keys, lead_keys


async def _resolve_stage(
    session: AsyncSession, intake: MappedIntake, *, default: str | None
) -> str | None:
    """A mapped stage wins over the form's default only when it names a
    real stage (by key or display name, any case)."""
    if not intake.pipeline_stage:
        return default
    pipeline = await get_pipeline_by_key(session, key=_LEADS_PIPELINE_KEY)
    lookup = build_stage_lookup(pipeline.stages) if pipeline is not None else {}
    resolved = lookup.get(intake.pipeline_stage.strip().lower())
    if resolved is not None:
        return resolved
    logger.warning(
        "lead intake: unknown mapped stage %r, using form default", intake.pipeline_stage
    )
    intake.keep_unmapped("lead.pipeline_stage", intake.pipeline_stage)
    return default


def _contact_payload(intake: MappedIntake, *, default_source: str, label: str) -> ContactCreate:
    """Build the contact; an invalid phone or email is dropped into
    ``unmapped`` instead of failing the lead."""
    fields: dict[str, Any] = {
        "full_name": intake.full_name or label,
        "phone": intake.phone,
        "email": intake.email,
        "source": intake.contact_source or default_source,
        "custom_data": intake.contact_custom,
    }
    try:
        payload = ContactCreate(**fields)
    except ValidationError as exc:
        bad = {err["loc"][0] for err in exc.errors() if err.get("loc")} & {"phone", "email"}
        if not bad:
            raise
        for key in sorted(bad):
            intake.keep_unmapped(f"contact.{key}", str(fields[key]))
            fields[key] = None
        payload = ContactCreate(**fields)
    if intake.full_name:
        return payload
    # No mapped name — label the contact by phone or email so it is findable.
    return payload.model_copy(update={"full_name": payload.phone or payload.email or label})


__all__ = ["MappedIntake", "apply_mapping", "describe_error", "ingest_mapped_lead"]
