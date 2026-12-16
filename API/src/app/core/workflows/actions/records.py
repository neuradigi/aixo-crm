"""Record-mutation action handlers for the workflows engine — Step 8.

Eight production handlers + one placeholder (the order module hasn't
shipped yet):

  * ``record.update_contact_field`` — patches a Contact via
    ``contacts.service.update_contact``.
  * ``record.update_lead_field``    — patches a Lead via
    ``leads.service.update_lead``.
  * ``record.update_lead_stage``    — convenience wrapper that mutates
    ``pipeline_stage`` + lets the downstream
    ``lead.status_changed`` publisher fire.
  * ``record.create_task``          — creates a Task via
    ``tasks.service.create_task``. Title + description support
    ``{{ contact.full_name }}`` style variable interpolation.
  * ``record.create_note``          — adds a timeline note via
    ``activities.service.log``.
  * ``record.create_appointment``   — schedules an appointment via
    ``appointments.service.create_appointment``.
  * ``record.create_invoice``       — creates a draft invoice via
    ``billing.service.create_draft``.

Cross-module discipline (per CLAUDE.md): every handler imports the
origin module's ``service.py`` — NEVER its ``data_access.py`` — so
the origin module's permission checks, custom-field validation,
audit emits, and downstream event publishers fire correctly.

The ``ActionResult.output`` of each handler carries the
new/updated record's id + the touched fields so downstream nodes
can branch on them via the engine's per-step output map.

Error policy: origin-service exceptions are caught + mapped to
``skip_reason`` shapes:

  * ``EntityNotFound`` / 404-shaped exceptions → ``target_not_found``
  * ``ValidationError`` / Pydantic ValidationError → ``validation_failed``
  * Permission denials (currently mostly 403 from the router layer
    — services raise these too if they enforce ownership) →
    ``permission_denied``
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError, model_validator

from src.app.core.workflows.actions import ActionConfig, register_action
from src.app.core.workflows.recipients import UserRef, resolve_user_ref

# --- Helpers -------------------------------------------------------------


def _result_sent(output: dict[str, Any]):
    """Standard success ActionResult shape — no edge label, no skip."""
    from src.app.core.workflows.engine import ActionResult

    return ActionResult(output=output)


def _result_skipped(reason: str, /, **extra: Any):
    from src.app.core.workflows.engine import ActionResult

    payload: dict[str, Any] = dict(extra) if extra else {}
    payload["skip_reason"] = reason
    return ActionResult(skip_reason=reason, output=payload)


def _render(value: Any, context: dict[str, Any]) -> Any:
    """Lenient template render against the context. Non-string
    values pass through unchanged so a node config like
    ``{"due_in_days": 7}`` doesn't get stringified."""
    if not isinstance(value, str):
        return value
    from src.app.core.templates.variables import resolve as render_resolve

    return render_resolve(value, context)


def _coerce_uuid(raw: Any) -> uuid.UUID | None:
    if raw is None:
        return None
    if isinstance(raw, uuid.UUID):
        return raw
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError):
        return None


def _resolve_target_contact_id(
    *, run, node: dict[str, Any], context: dict[str, Any]
) -> uuid.UUID | None:
    """Honour ``config.contact_id_source`` per the spec.

    Valid sources:
      * ``"run.contact_id"`` (default) — the run row's contact.
      * ``"trigger_payload.<dot-path>"`` — walk the trigger payload.

    Returns None when the source doesn't resolve."""
    cfg = node.get("config") or {}
    source = cfg.get("contact_id_source") or "run.contact_id"
    if source == "run.contact_id":
        return getattr(run, "contact_id", None)
    if isinstance(source, str) and source.startswith("trigger_payload."):
        path = source.split(".", 1)[1]
        cursor: Any = context.get("trigger_payload") or {}
        for segment in path.split("."):
            if not isinstance(cursor, dict) or segment not in cursor:
                return None
            cursor = cursor[segment]
        return _coerce_uuid(cursor)
    return None


def _resolve_target_lead_id(*, node: dict[str, Any], context: dict[str, Any]) -> uuid.UUID | None:
    """The trigger payload's ``lead_id`` or ``lead.id`` is the
    default target. Operators can override via ``config.lead_id``
    (typically resolved via a prior step's output)."""
    cfg = node.get("config") or {}
    explicit = cfg.get("lead_id")
    if explicit:
        return _coerce_uuid(explicit)

    payload = context.get("trigger_payload") or {}
    direct = payload.get("lead_id")
    if direct:
        return _coerce_uuid(direct)
    lead = payload.get("lead")
    if isinstance(lead, dict):
        return _coerce_uuid(lead.get("id"))
    return None


_CUSTOM_DATA_PREFIX = "custom_data."


def custom_field_key(path: str) -> str | None:
    """The custom-field key ``path`` names (``custom_data.<key>``), or
    ``None`` when it isn't a single custom field."""
    if not path.startswith(_CUSTOM_DATA_PREFIX):
        return None
    key = path[len(_CUSTOM_DATA_PREFIX) :]
    return key if key and "." not in key else None


def _field_patch(path: str, value: Any, schema: type[BaseModel]) -> dict[str, Any] | None:
    """The update payload that sets ``path`` to ``value``, or ``None``
    when a workflow may not write that path.

    Writable: ``custom_data.<key>`` (one custom field — the service
    merges it and rejects a key the org hasn't defined), or a plain
    field of the entity's update schema. References (``*_id`` — owner,
    contact) and the whole ``custom_data`` object are not writable
    here; an unknown path is refused rather than silently dropped.
    Saving checks the narrower :data:`RECORD_FIELDS`; this run-time
    rule stays as wide so steps saved before that keep running.
    """
    key = custom_field_key(path)
    if key is not None:
        return {"custom_data": {key: value}}
    if (
        path == "custom_data"
        or path.startswith(_CUSTOM_DATA_PREFIX)
        or path.endswith("_id")
        or path not in schema.model_fields
    ):
        return None
    return {path: value}


def _classify_exception(exc: BaseException) -> tuple[str, str]:
    """Map an origin-service exception to a (skip_reason, error_msg)
    pair. Falls through to ``("validation_failed", str(exc))`` for
    anything not pattern-matched so the run-history view still
    surfaces the message."""
    if isinstance(exc, HTTPException):
        status_code = exc.status_code
        if status_code in (401, 403):
            return "permission_denied", str(exc.detail)
        if status_code == 404:
            return "target_not_found", str(exc.detail)
        if status_code in (400, 409, 422):
            return "validation_failed", str(exc.detail)
        return "validation_failed", str(exc.detail)
    if isinstance(exc, ValidationError):
        return "validation_failed", str(exc)
    if isinstance(exc, PermissionError):
        return "permission_denied", str(exc)
    if isinstance(exc, LookupError):
        return "target_not_found", str(exc)
    if isinstance(exc, ValueError):
        return "validation_failed", str(exc)
    return "validation_failed", str(exc)


# --- Update handlers -----------------------------------------------------


async def _update_contact_field(session, *, run, step_run, node, context):
    from src.app.core.contacts import service as contacts_service
    from src.app.core.contacts.schemas import ContactUpdate

    cfg = node.get("config") or {}
    contact_id = _resolve_target_contact_id(run=run, node=node, context=context)
    if contact_id is None:
        return _result_skipped("target_not_found", reason="no_contact_id")

    field_path = cfg.get("field_path")
    if not isinstance(field_path, str) or not field_path:
        return _result_skipped("validation_failed", reason="missing_field_path")

    new_value = _render(cfg.get("value"), context)
    update_payload = _field_patch(field_path, new_value, ContactUpdate)
    if update_payload is None:
        return _result_skipped("validation_failed", reason="field_not_editable")

    try:
        patch = ContactUpdate(**update_payload)
    except ValidationError as exc:
        return _result_skipped("validation_failed", error=str(exc))

    try:
        updated = await contacts_service.update_contact(
            session,
            contact_id=contact_id,
            payload=patch,
            org_id=run.org_id,
            merge_custom_data="custom_data" in update_payload,
        )
    except Exception as exc:
        reason, msg = _classify_exception(exc)
        return _result_skipped(reason, error=msg)

    return _result_sent(
        {
            "contact_id": str(updated.id),
            "updated_field": field_path,
            "updated_value": new_value,
        }
    )


async def _update_lead_field(session, *, run, step_run, node, context):
    from src.app.core.leads import service as leads_service
    from src.app.core.leads.schemas import LeadUpdate

    cfg = node.get("config") or {}
    lead_id = _resolve_target_lead_id(node=node, context=context)
    if lead_id is None:
        return _result_skipped("target_not_found", reason="no_lead_id")

    field_path = cfg.get("field_path")
    if not isinstance(field_path, str) or not field_path:
        return _result_skipped("validation_failed", reason="missing_field_path")

    new_value = _render(cfg.get("value"), context)
    update_payload = _field_patch(field_path, new_value, LeadUpdate)
    if update_payload is None:
        return _result_skipped("validation_failed", reason="field_not_editable")

    try:
        patch = LeadUpdate(**update_payload)
    except ValidationError as exc:
        return _result_skipped("validation_failed", error=str(exc))

    try:
        updated = await leads_service.update_lead(
            session,
            lead_id=lead_id,
            payload=patch,
            merge_into_org=run.org_id if "custom_data" in update_payload else None,
        )
    except Exception as exc:
        reason, msg = _classify_exception(exc)
        return _result_skipped(reason, error=msg)

    return _result_sent(
        {
            "lead_id": str(updated.id),
            "updated_field": field_path,
            "updated_value": new_value,
        }
    )


async def _update_lead_stage(session, *, run, step_run, node, context):
    """Move the lead to ``pipeline_stage`` through the pipeline engine
    (``leads.service.move_stage_for_lead``) — the same path as a kanban
    drag: status kept in sync, won / lost stamped, activity logged,
    ``lead.status_changed`` published. A Lost stage needs
    ``lost_reason`` in the node config."""
    from src.app.core.leads import service as leads_service

    cfg = node.get("config") or {}
    lead_id = _resolve_target_lead_id(node=node, context=context)
    if lead_id is None:
        return _result_skipped("target_not_found", reason="no_lead_id")

    new_stage = _render(cfg.get("pipeline_stage"), context)
    if not isinstance(new_stage, str) or not new_stage.strip():
        return _result_skipped("validation_failed", reason="missing_pipeline_stage")

    try:
        updated = await leads_service.move_stage_for_lead(
            session,
            lead_id=lead_id,
            to_stage=new_stage.strip(),
            user_id=getattr(run, "created_by_user_id", None),
            lost_reason=cfg.get("lost_reason"),
            lost_reason_other=cfg.get("lost_reason_other"),
        )
    except Exception as exc:
        reason, msg = _classify_exception(exc)
        return _result_skipped(reason, error=msg)

    return _result_sent(
        {
            "lead_id": str(updated.id),
            "pipeline_stage": updated.pipeline_stage,
        }
    )


# --- Step contracts (tasks/workflow-builder-contract steps 11-12) --------


@dataclass(frozen=True, slots=True)
class RecordField:
    """One of a record's own fields an Update field step may set.
    ``type`` uses the custom-field type names, so the editor renders
    both kinds of field alike."""

    path: str
    label: str
    type: str


#: What a rep edits on the record. References (owner, contact), tags
#: (the tag steps), the lead's source (where it came from) and stage
#: (Move stage) aren't set through Update field.
RECORD_FIELDS: dict[str, tuple[RecordField, ...]] = {
    "contact": (
        RecordField("full_name", "Full name", "text"),
        RecordField("email", "Email", "email"),
        RecordField("phone", "Phone", "phone"),
        RecordField("source", "Source", "text"),
    ),
    "lead": (
        RecordField("budget", "Budget", "currency"),
        RecordField("currency", "Currency code", "text"),
        RecordField("expected_close_date", "Expected close date", "date"),
    ),
}

#: Field types whose value is text, so it may hold ``{{variables}}``
#: (filled in, then checked, when the step runs).
TEXT_FIELD_TYPES = frozenset({"text", "email", "phone"})

FieldValue = (
    bool
    | int
    | float
    | Annotated[str, Field(min_length=1, max_length=2000)]
    | Annotated[list[str], Field(min_length=1, max_length=100)]
)


def _is_variable(field_type: str, value: Any) -> bool:
    return field_type in TEXT_FIELD_TYPES and isinstance(value, str) and "{{" in value


def _update_schema(entity: str) -> type[BaseModel]:
    if entity == "lead":
        from src.app.core.leads.schemas import LeadUpdate

        return LeadUpdate
    from src.app.core.contacts.schemas import ContactUpdate

    return ContactUpdate


def custom_value_problem(field_type: str, choices: list[str] | None, value: Any) -> str | None:
    """Why ``value`` can't go into a custom field of ``field_type`` (a
    list field also checks its ``choices``), or ``None``."""
    from src.app.core.custom_fields.models import FieldType
    from src.app.shared.custom_fields.coercion import coerce_value

    if _is_variable(field_type, value):
        return None
    try:
        coerce_value(FieldType(field_type), "value", value)
    except HTTPException as exc:
        return str(exc.detail).split(": ", 1)[-1]
    if field_type in ("select", "multiselect") and choices is not None:
        picked = value if isinstance(value, list) else [value]
        unknown = [v for v in picked if v not in choices]
        if unknown:
            return f"not one of the field's choices: {', '.join(map(str, unknown))}"
    return None


class _UpdateFieldConfig(ActionConfig):
    """Update field: ``field_path`` is one of :data:`RECORD_FIELDS` or
    ``custom_data.<key>`` (the custom field and the value's type are
    checked against the org at live save); ``value`` is what it's set to."""

    entity: ClassVar[str]

    field_path: str = Field(min_length=1, max_length=128)
    value: FieldValue

    @model_validator(mode="after")
    def _a_field_the_step_may_set(self) -> _UpdateFieldConfig:
        if custom_field_key(self.field_path) is not None:
            return self
        field = next((f for f in RECORD_FIELDS[self.entity] if f.path == self.field_path), None)
        if field is None:
            raise ValueError(f"a workflow can't set the {self.entity}'s '{self.field_path}'")
        if not _is_variable(field.type, self.value):
            try:
                _update_schema(self.entity).model_validate({field.path: self.value})
            except ValidationError as exc:
                raise ValueError(f"{field.label}: {exc.errors()[0]['msg']}") from exc
        return self


class UpdateContactFieldConfig(_UpdateFieldConfig):
    entity: ClassVar[str] = "contact"


class UpdateLeadFieldConfig(_UpdateFieldConfig):
    entity: ClassVar[str] = "lead"


class MoveStageConfig(ActionConfig):
    """``record.update_lead_stage``: the leads pipeline stage's ``key``
    (checked against the org at live save, where a Lost stage also needs
    ``lost_reason``)."""

    pipeline_stage: str = Field(min_length=1, max_length=64)
    lost_reason: str | None = Field(default=None, max_length=32)
    lost_reason_other: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def _a_known_reason(self) -> MoveStageConfig:
        from src.app.core.leads.schemas import LOST_REASONS

        if self.lost_reason is not None and self.lost_reason not in LOST_REASONS:
            raise ValueError(f"lost_reason must be one of {', '.join(LOST_REASONS)}")
        if self.lost_reason == "other" and not (self.lost_reason_other or "").strip():
            raise ValueError("say why the lead was lost")
        return self


class CreateNoteConfig(ActionConfig):
    """``record.create_note``: a note on the contact's timeline;
    ``body`` may hold ``{{variables}}``."""

    body: str = Field(min_length=1, max_length=5000)


class CreateTaskConfig(ActionConfig):
    """``record.create_task``: what, when, who (D12 user reference;
    none = unassigned) and what it's linked to."""

    title: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=5000)
    due_in_days: int = Field(default=1, ge=0, le=365)
    priority: Literal["low", "med", "high"] = "med"
    related_to: Literal["lead", "contact"] | None = None
    assignee: UserRef | None = None


class CreateAppointmentConfig(ActionConfig):
    """``record.create_appointment``: with whom (D12), when and how long."""

    title: str = Field(min_length=1, max_length=255)
    purpose: str | None = Field(default=None, max_length=64)
    location: str | None = Field(default=None, max_length=255)
    start_in_hours: int = Field(default=24, ge=1, le=24 * 90)
    duration_min: int = Field(default=30, ge=5, le=24 * 60)
    assignee: UserRef


#: Bounds that keep a whole invoice inside its 12-digit amount columns
#: (20 lines of 1,000 x 10,000,000, plus tax up to 100 %).
MAX_INVOICE_LINES = 20
MAX_LINE_QTY = 1_000
MAX_UNIT_PRICE = Decimal("10000000")


class InvoiceLineConfig(ActionConfig):
    """One invoice line. ``description`` may hold ``{{variables}}``;
    ``tax_pct`` ``None`` = the company's tax rate."""

    description: str = Field(min_length=1, max_length=255)
    qty: int = Field(default=1, ge=1, le=MAX_LINE_QTY)
    unit_price: Decimal = Field(ge=0, le=MAX_UNIT_PRICE, decimal_places=2)
    tax_pct: Decimal | None = Field(default=None, ge=0, le=100, decimal_places=2)


class CreateInvoiceConfig(ActionConfig):
    """``record.create_invoice``: a draft for the run's contact, in the
    company's currency, with its lines."""

    notes: str | None = Field(default=None, max_length=2000)
    lines: list[InvoiceLineConfig] = Field(min_length=1, max_length=MAX_INVOICE_LINES)


async def _step_user(
    session, *, run, cfg: dict[str, Any], context, legacy_key: str
) -> tuple[uuid.UUID | None, str | None]:
    """The step's user from ``assignee`` (D12). Workflows saved before
    step 11 may hold a bare user id under ``legacy_key`` instead; it is
    resolved the same way (active member of the run's org)."""
    ref = cfg.get("assignee")
    if not isinstance(ref, dict) and cfg.get(legacy_key):
        ref = {"kind": "user", "user_id": cfg.get(legacy_key)}
    return await resolve_user_ref(session, run=run, ref=ref, context=context)


# --- Create handlers -----------------------------------------------------


async def _end_of_org_today(session, *, org_id: uuid.UUID) -> datetime:
    """23:59 today in the org's timezone — "due in 0 days" means due
    today, not "no due date", and not overdue the moment it's made."""
    from src.app.core.tenants import data_access as tenants_da
    from src.app.core.workflows.local_time import at_local, zone

    org = await tenants_da.get_organization_by_id(session, org_id)
    tz = zone(org.timezone if org is not None else None)
    return at_local(datetime.now(tz).date(), time(23, 59), tz)


async def _create_task(session, *, run, step_run, node, context):
    from src.app.core.tasks import service as tasks_service
    from src.app.core.tasks.schemas import TaskCreate

    cfg = node.get("config") or {}
    title = _render(cfg.get("title"), context)
    if not isinstance(title, str) or not title.strip():
        return _result_skipped("validation_failed", reason="missing_title")

    description = _render(cfg.get("description"), context)
    due_in_days = cfg.get("due_in_days")
    due_at: datetime | None = None
    if isinstance(due_in_days, (int, float)) and due_in_days > 0:
        due_at = datetime.now(UTC) + timedelta(days=int(due_in_days))
    elif due_in_days == 0:
        due_at = await _end_of_org_today(session, org_id=run.org_id)

    priority = cfg.get("priority", "med")
    related_to = cfg.get("related_to")
    related_entity_type: str | None = None
    related_entity_id: uuid.UUID | None = None
    if related_to in ("contact", "lead", "appointment", "quote", "invoice"):
        related_entity_type = related_to
        if related_to == "contact":
            related_entity_id = getattr(run, "contact_id", None)
        elif related_to == "lead":
            related_entity_id = _resolve_target_lead_id(node=node, context=context)

    assignee_id: uuid.UUID | None = None
    if cfg.get("assignee") or cfg.get("assignee_user_id"):
        assignee_id, reason = await _step_user(
            session, run=run, cfg=cfg, context=context, legacy_key="assignee_user_id"
        )
        if reason is not None:
            return _result_skipped("target_not_found", reason=reason)
    if related_entity_id is None:
        # Nothing to link (no lead on this run) — the task stays unlinked.
        related_entity_type = None

    actor_user_id = (
        getattr(run, "created_by_user_id", None)
        or assignee_id
        or uuid.uuid4()  # System-author fallback; tasks service requires non-null.
    )

    try:
        payload = TaskCreate(
            title=title,
            description=description if isinstance(description, str) else None,
            due_at=due_at,
            assigned_to_id=assignee_id,
            related_entity_type=related_entity_type,
            related_entity_id=related_entity_id,
            priority=priority,
        )
    except ValidationError as exc:
        return _result_skipped("validation_failed", error=str(exc))

    try:
        task = await tasks_service.create_task(
            session,
            org_id=run.org_id,
            current_user_id=actor_user_id,
            payload=payload,
            created_by_system=True,
        )
    except Exception as exc:
        reason, msg = _classify_exception(exc)
        return _result_skipped(reason, error=msg)

    return _result_sent(
        {
            "task_id": str(task.id),
            "task_title": task.title,
            "task_due_at": (task.due_at.isoformat() if task.due_at else None),
            "task_assignee_id": (str(task.assigned_to_id) if task.assigned_to_id else None),
        }
    )


async def _create_note(session, *, run, step_run, node, context):
    """Adds a free-text note to the contact's activity timeline.
    Uses ``activities.service.log`` which already handles tenant
    context + audit emits."""
    from src.app.core import activities
    from src.app.core.activities.models import ActivityType

    cfg = node.get("config") or {}
    contact_id = _resolve_target_contact_id(run=run, node=node, context=context)
    if contact_id is None:
        return _result_skipped("target_not_found", reason="no_contact_id")

    body = _render(cfg.get("body"), context)
    if not isinstance(body, str) or not body.strip():
        return _result_skipped("validation_failed", reason="missing_body")

    try:
        await activities.log(
            entity_type="contact",
            entity_id=contact_id,
            type=ActivityType.note,
            payload={"text": body.strip()},
            org_id=run.org_id,
        )
    except Exception as exc:
        reason, msg = _classify_exception(exc)
        return _result_skipped(reason, error=msg)

    return _result_sent({"contact_id": str(contact_id), "note_body": body.strip()})


async def _create_appointment(session, *, run, step_run, node, context):
    from src.app.core.appointments import service as appointments_service
    from src.app.core.appointments.schemas import AppointmentCreate

    cfg = node.get("config") or {}
    contact_id = _resolve_target_contact_id(run=run, node=node, context=context)
    if contact_id is None:
        return _result_skipped("target_not_found", reason="no_contact_id")

    title = _render(cfg.get("title"), context)
    if not isinstance(title, str) or not title.strip():
        return _result_skipped("validation_failed", reason="missing_title")

    hours = cfg.get("start_in_hours")
    if not isinstance(hours, (int, float)):
        # Saved before step 11: whole days.
        days = cfg.get("delay_days", 1)
        hours = (int(days) if isinstance(days, (int, float)) else 1) * 24
    scheduled_at = datetime.now(UTC) + timedelta(hours=int(hours))

    duration_min = cfg.get("duration_min", 30)
    assigned_to_id, reason = await _step_user(
        session, run=run, cfg=cfg, context=context, legacy_key="assigned_to_id"
    )
    if assigned_to_id is None:
        return _result_skipped("target_not_found", reason=reason)

    location = _render(cfg.get("location"), context)
    purpose = _render(cfg.get("purpose"), context)

    try:
        payload = AppointmentCreate(
            contact_id=contact_id,
            title=title.strip(),
            purpose=purpose if isinstance(purpose, str) else None,
            scheduled_at=scheduled_at,
            duration_min=int(duration_min),
            location=location if isinstance(location, str) else None,
            assigned_to_id=assigned_to_id,
        )
    except ValidationError as exc:
        return _result_skipped("validation_failed", error=str(exc))

    actor_user_id = getattr(run, "created_by_user_id", None) or assigned_to_id

    try:
        appt = await appointments_service.create_appointment(
            session,
            org_id=run.org_id,
            current_user_id=actor_user_id,
            payload=payload,
        )
    except Exception as exc:
        reason, msg = _classify_exception(exc)
        return _result_skipped(reason, error=msg)

    return _result_sent(
        {
            "appointment_id": str(appt.id),
            "appointment_scheduled_at": appt.scheduled_at.isoformat(),
        }
    )


async def _create_invoice(session, *, run, step_run, node, context):
    """Drafts an invoice for the run's contact with the step's lines in
    one transaction (``billing.service.create_draft``): a line that
    doesn't fit skips the step and nothing is saved."""
    from src.app.core.billing import service as billing_service
    from src.app.core.billing.schemas import InvoiceCreate, InvoiceLineCreate

    cfg = node.get("config") or {}
    rows = cfg.get("lines")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        return _result_skipped("validation_failed", reason="no_lines")
    notes = cfg.get("notes")
    try:
        lines = [
            InvoiceLineCreate(
                description=_render(row.get("description"), context),
                qty=row.get("qty", 1),
                unit_price=row.get("unit_price"),
                tax_pct=row.get("tax_pct"),
            )
            for row in rows
        ]
        payload = InvoiceCreate(
            contact_id=_resolve_target_contact_id(run=run, node=node, context=context),
            notes=_render(notes, context) if isinstance(notes, str) else None,
        )
    except ValidationError as exc:
        return _result_skipped("validation_failed", error=str(exc))

    try:
        invoice = await billing_service.create_draft(
            session,
            org_id=run.org_id,
            user_id=getattr(run, "created_by_user_id", None),
            payload=payload,
            lines=lines,
        )
    except Exception as exc:
        reason, msg = _classify_exception(exc)
        return _result_skipped(reason, error=msg)

    return _result_sent(
        {
            "invoice_id": str(invoice.id),
            "invoice_currency": invoice.currency,
            "invoice_total": str(invoice.total),
            "line_count": len(lines),
        }
    )


# --- Registration -------------------------------------------------------


def register() -> None:
    """Register the 7 record handlers. Idempotent."""
    register_action(
        "record.update_contact_field",
        lambda: _update_contact_field,
        config_model=UpdateContactFieldConfig,
        required_permission="contacts.write",
    )
    register_action(
        "record.update_lead_field",
        lambda: _update_lead_field,
        config_model=UpdateLeadFieldConfig,
        required_permission="leads.write",
    )
    register_action(
        "record.update_lead_stage",
        lambda: _update_lead_stage,
        config_model=MoveStageConfig,
        required_permission="leads.write",
    )
    register_action("record.create_task", lambda: _create_task, config_model=CreateTaskConfig)
    register_action("record.create_note", lambda: _create_note, config_model=CreateNoteConfig)
    register_action(
        "record.create_appointment",
        lambda: _create_appointment,
        config_model=CreateAppointmentConfig,
    )
    register_action(
        "record.create_invoice",
        lambda: _create_invoice,
        config_model=CreateInvoiceConfig,
        required_permission="billing.write",
    )


# Side-effect registration on import.
register()


__all__ = [
    "RECORD_FIELDS",
    "RecordField",
    "custom_field_key",
    "custom_value_problem",
    "register",
]
