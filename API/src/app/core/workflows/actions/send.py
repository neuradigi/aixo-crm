"""Send-action handlers for the workflows engine — Step 7.

Seven handlers, one per channel, all conforming to the
:class:`core.workflows.engine.ActionHandler` shape:

  ``async def handle(session, *, run, step_run, node, context) -> ActionResult``

Each handler:

  1. Resolves the recipient via the
     :mod:`core.workflows.recipients` registry. Missing recipient →
     ``ActionResult(skip_reason='recipient_not_found')``.
  2. Loads the template referenced by ``node.config.template_id``
     from :mod:`core.templates.data_access`. Missing template →
     ``ActionResult(skip_reason='template_missing')``; a template that
     can't go out on the step's channel (:func:`send_blocker`) → skipped
     with that reason.
  3. Runs the compliance gate (:func:`_gate_or_skip`) with the
     category the template sets (:func:`_effective_category`):
     opt-out / frequency cap → skipped; quiet hours →
     ``ActionResult.defer_until`` and the engine holds the run on
     this step until morning.
  4. Renders body + subject via the templates module's lenient
     :func:`render` (template-library Step 2).
  5. Ships via the matching channel transport. Email goes through
     :func:`shared.email.get_email_backend`; WhatsApp / SMS /
     Facebook / Instagram / push go through the conversations
     adapter registry; Slack uses the minimal client at
     :mod:`core.integrations.slack`.
  6. Returns ``ActionResult`` with ``output={'channel_message_id',
     'rendered_subject', 'rendered_body'}`` so the run-history view
     can show the exact send.

Errors from the channel transport are caught + persisted as
``skip_reason='channel_error'`` with the error message in
``output['error']`` so the run continues (the engine's outer
exception path is reserved for un-typed runtime crashes; a Slack
500 is a routine outage that we surface to the operator rather
than killing the workflow).
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from src.app.core.workflows.actions import ActionConfig, TemplateId, register_action
from src.app.core.workflows.recipients import (
    UnknownResolver,
)
from src.app.core.workflows.recipients import (
    resolve as resolve_recipient,
)

logger = logging.getLogger(__name__)


# Legacy UI values shipped before the frontend recipient dropdown was
# aligned with the resolver registry. Rewrites keep old workflow JSON
# resolving without a data migration; new writes use the canonical keys.
_LEGACY_RECIPIENT_ALIASES: dict[str, str] = {
    "workflow.owner.email": "user.email",
    "lead.owner.email": "lead.owner",
}


# --- Step contracts (tasks/workflow-builder-contract step 14) -----------


class _SendConfig(ActionConfig):
    """A send step: the template (sendable on the step's channel —
    checked at live save, :func:`send_blocker`), who gets it, and an
    optional category. The template decides the category; only
    ``marketing`` here changes anything (stricter)."""

    template_id: TemplateId
    recipient: str
    recipient_custom: str | None = Field(default=None, max_length=255)
    category: Literal["marketing", "transactional", "service"] | None = None

    @model_validator(mode="after")
    def _custom_needs_where(self) -> _SendConfig:
        if self.recipient == "custom" and not (self.recipient_custom or "").strip():
            raise ValueError("say where to send it (recipient_custom)")
        return self


class SendEmailConfig(_SendConfig):
    recipient: Literal["contact.email", "lead.owner", "user.email", "custom"]


class SendPhoneConfig(_SendConfig):
    """WhatsApp and SMS: the contact's phone, or a path / number."""

    recipient: Literal["contact.phone", "custom"]


_SlotNumber = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,2}$")]
_SlotValue = Annotated[str, Field(max_length=1024)]
_SlotFallback = Annotated[str, Field(max_length=255)]


class SendWhatsAppConfig(SendPhoneConfig):
    """WhatsApp also maps each numbered slot of its template (``{{1}}``)
    to a value: text, ``{{contact.first_name}}``-style variables from
    the run, or both — and optionally what to send when it comes out
    empty (``fallbacks``)."""

    variables: dict[_SlotNumber, _SlotValue] = Field(default_factory=dict)
    fallbacks: dict[_SlotNumber, _SlotFallback] = Field(default_factory=dict)


#: The send steps with a template picker -> the channel they send on.
SEND_STEP_CHANNELS: dict[str, str] = {
    "send.email": "email",
    "send.whatsapp": "whatsapp",
    "send.sms": "sms",
}


def send_blocker(template, wa_row, channel: str, variables: Any = None) -> str | None:
    """Why ``template`` can't go out on a ``channel`` send step, or
    ``None`` (D13). Like Update Status, the template must be of that
    channel, published, turned on and — WhatsApp — Meta-approved. A
    WhatsApp one also needs every parameter filled: the step fills named
    variables from the run's data and each numbered slot from
    ``variables`` (the step's slot → value map), so a slot with no
    value (``template_slot_unmapped``), a media header or a button that
    takes a value blocks it. Email and SMS steps also fill the run's
    event values (task, invoice, appointment …), which Update Status's
    email fill rule doesn't know, so that rule isn't applied.
    ``wa_row`` is the WhatsApp template's extension row."""
    from src.app.core.conversations.models import ConversationChannel
    from src.app.core.conversations.template_send_service import (
        auto_send_blocker_for,
        template_unavailable_reason,
    )
    from src.app.core.integrations.whatsapp.meta_variables import numbered_slots

    target = ConversationChannel(channel)
    reason = template_unavailable_reason(template, channels=(target,))
    if reason is None and target == ConversationChannel.whatsapp:
        reason = auto_send_blocker_for(template, wa_row, step_fills=True)
        mapped = variables if isinstance(variables, dict) else {}
        if reason is None and any(
            not str(mapped.get(slot) or "").strip() for slot in numbered_slots(template.body_text)
        ):
            reason = "template_slot_unmapped"
    return reason


# --- Internal helpers ---------------------------------------------------


def _effective_category(template, node: dict[str, Any]) -> str:
    """Compliance category of a send (workflow-sequences Step 3).

    The **template** decides: ``transactional`` / ``service`` templates
    keep their category, everything else is ``marketing``. A node's
    ``config.category`` may only make it stricter (``"marketing"``),
    never looser — so nobody editing a workflow can push a promo past
    opt-out, quiet hours and frequency caps."""
    from src.app.core.templates.models import TemplateCategory

    if (node.get("config") or {}).get("category") == TemplateCategory.marketing.value:
        return TemplateCategory.marketing.value
    category = getattr(template, "category", None)
    if category in (TemplateCategory.transactional, TemplateCategory.service):
        return category.value
    return TemplateCategory.marketing.value


async def _already_sent_today(session, *, run, template) -> bool:
    """The person already got this template today (org time) from any
    workflow step — the same email never goes twice in one day (two
    leads in one sequence, merged contacts, repeated form fills;
    workflow-sequences O1)."""
    contact_id = getattr(run, "contact_id", None)
    if contact_id is None:
        return False
    from datetime import UTC, datetime, time

    from src.app.core.tenants import data_access as tenants_da
    from src.app.core.workflows import data_access as workflows_da
    from src.app.core.workflows.local_time import at_local, zone

    org = await tenants_da.get_organization_by_id(session, run.org_id)
    tz = zone(org.timezone if org is not None else None)
    today = datetime.now(UTC).astimezone(tz).date()
    return await workflows_da.sent_template_since(
        session,
        org_id=run.org_id,
        contact_id=contact_id,
        template_id=str(template.id),
        since=at_local(today, time(0), tz),
    )


async def _gate_or_skip(
    *,
    session,
    run,
    node: dict[str, Any],
    recipient: str | None,
    channel: str,
    category: str,
):
    """Run the compliance pre-flight (:func:`compliance.check_send`)
    and translate the decision into either ``None`` (proceed) or an
    :class:`ActionResult` the Send handler returns immediately:

      * ``Skip(reason)`` — skipped step.
      * ``Defer(until, reason)`` — ``ActionResult.defer_until``; the
        engine holds the run on this node until then and the send is
        tried again (with the whole gate) when the sweep resumes it."""
    from src.app.core.workflows.compliance import Allow, Defer, Skip, check_send
    from src.app.core.workflows.engine import ActionResult

    decision = await check_send(
        session,
        run=run,
        node=node,
        recipient=recipient,
        channel=channel,
        category=category,
    )
    if isinstance(decision, Allow):
        return None
    if isinstance(decision, Skip):
        return ActionResult(
            skip_reason=decision.reason,
            output={"skip_reason": decision.reason},
        )
    if isinstance(decision, Defer):
        return ActionResult(
            skip_reason=decision.reason,
            defer_until=decision.until,
            output={
                "skip_reason": decision.reason,
                "deferred_until": decision.until.isoformat(),
            },
        )
    return None


async def _maybe_bump_schedule_empty_fires(session, *, run, reason: str) -> None:
    """workflow-scheduling Step 6 — when a scheduled run resolves to
    ``recipient_not_found`` (the closest signal to "audience empty"
    the send layer surfaces), bump the schedule's
    ``consecutive_empty_fires`` counter. When 20 fires in a row hit
    that path, the service deactivates the schedule + emails the
    workflow owner.

    Best-effort — never raises into the send handler. Only fires
    when ``run.trigger_kind == 'schedule'`` (event / manual runs
    don't participate in the counter).
    """
    from src.app.core.workflows.models import TriggerKind
    from src.app.core.workflows.service import (
        CONSECUTIVE_EMPTY_DEACTIVATION_THRESHOLD,
        deactivate_schedule_for_empty_fires,
        increment_consecutive_empty_fires_service,
    )

    if reason != "recipient_not_found":
        return
    trigger_kind = getattr(run, "trigger_kind", None)
    schedule_id = getattr(run, "trigger_source_id", None)
    if trigger_kind != TriggerKind.schedule or schedule_id is None:
        return
    try:
        new_count = await increment_consecutive_empty_fires_service(
            session, org_id=run.org_id, schedule_id=schedule_id
        )
        await session.commit()
        if new_count >= CONSECUTIVE_EMPTY_DEACTIVATION_THRESHOLD:
            await deactivate_schedule_for_empty_fires(
                session, org_id=run.org_id, schedule_id=schedule_id
            )
    except Exception:
        logger.exception(
            "workflows.send empty_fire_bump_failed run=%s schedule=%s",
            getattr(run, "id", None),
            schedule_id,
        )


async def _maybe_reset_schedule_empty_fires(session, *, run) -> None:
    """workflow-scheduling Step 6 — after a successful send from a
    scheduled run, reset the empty-fires counter. Signals the
    schedule is doing something useful; the deactivation threshold
    only trips on CONSECUTIVE empty fires."""
    from src.app.core.workflows.models import TriggerKind
    from src.app.core.workflows.service import reset_consecutive_empty_fires_service

    trigger_kind = getattr(run, "trigger_kind", None)
    schedule_id = getattr(run, "trigger_source_id", None)
    if trigger_kind != TriggerKind.schedule or schedule_id is None:
        return
    try:
        await reset_consecutive_empty_fires_service(
            session, org_id=run.org_id, schedule_id=schedule_id
        )
        await session.commit()
    except Exception:
        logger.exception(
            "workflows.send empty_fire_reset_failed run=%s schedule=%s",
            getattr(run, "id", None),
            schedule_id,
        )


async def _resolve_recipient_or_skip(
    session, *, run, node: dict[str, Any], context: dict[str, Any]
):
    """Pull the recipient string out of the resolver registry +
    return either ``(recipient, None)`` or ``(None, skip_reason)``
    so the caller can early-return cleanly."""
    cfg = node.get("config") or {}
    raw = cfg.get("recipient")
    if isinstance(raw, str) and raw:
        kind = raw
    elif isinstance(raw, dict):
        kind = raw.get("kind")
    else:
        kind = None
    if not isinstance(kind, str) or not kind:
        return None, "recipient_kind_missing"

    # Legacy UI values (shipped before the frontend was aligned with the
    # resolver registry keys). Rewrite in-place so old workflow JSON
    # still resolves; new UI writes the canonical keys directly.
    kind = _LEGACY_RECIPIENT_ALIASES.get(kind, kind)

    try:
        recipient = await resolve_recipient(kind, session, run=run, node=node, context=context)
    except UnknownResolver as exc:
        logger.warning(
            "workflows.send unknown_resolver kind=%s node=%s",
            kind,
            node.get("id"),
        )
        return None, f"unknown_resolver:{exc.name}"

    if not recipient:
        # workflow-scheduling Step 6 — record the empty fire against
        # the parent schedule (if this run was schedule-triggered).
        # Fires deactivation at the CONSECUTIVE_EMPTY_DEACTIVATION_
        # THRESHOLD (README-locked at 20).
        await _maybe_bump_schedule_empty_fires(session, run=run, reason="recipient_not_found")
        return None, "recipient_not_found"
    # Successful recipient resolution — reset the empty-fires
    # counter so a schedule doing useful work isn't deactivated by
    # historical empty fires. Best-effort; a failure here doesn't
    # block the send.
    await _maybe_reset_schedule_empty_fires(session, run=run)
    return recipient, None


async def _load_template(session, *, run, template_id_raw: Any):
    """Resolve the template referenced by the node's config.
    Returns ``(template, None)`` or ``(None, skip_reason)``."""
    if template_id_raw is None:
        return None, "template_id_missing"
    try:
        template_id = (
            template_id_raw
            if isinstance(template_id_raw, uuid.UUID)
            else uuid.UUID(str(template_id_raw))
        )
    except (ValueError, TypeError):
        return None, "template_id_malformed"

    from src.app.core.templates import data_access as templates_da

    template = await templates_da.get_template(session, org_id=run.org_id, template_id=template_id)
    if template is None:
        return None, "template_missing"
    return template, None


async def _sendable_template(session, *, run, node: dict[str, Any], channel: str):
    """The step's template when it can go out on ``channel``:
    ``(template, None)`` or ``(None, skip_reason)``. Re-checked on every
    send — the template may have been archived, turned off or lost its
    approval since the workflow went live."""
    cfg = node.get("config") or {}
    template, skip = await _load_template(session, run=run, template_id_raw=cfg.get("template_id"))
    if skip is not None:
        return None, skip
    wa_row = None
    if channel == "whatsapp":
        from src.app.core.integrations.whatsapp import data_access as wa_da

        wa_row = await wa_da.get_by_message_template_id(session, template.id, org_id=run.org_id)
    blocker = send_blocker(template, wa_row, channel, cfg.get("variables"))
    return (None, blocker) if blocker is not None else (template, None)


def _render_template(template, context: dict[str, Any]) -> tuple[str, str | None]:
    """Lenient render via the templates module's resolver — missing
    variables substitute to empty strings so a slightly-stale
    payload doesn't crash the send."""
    from src.app.core.templates.variables import resolve as render

    rendered_body = render(template.body_text or "", context)
    rendered_subject = render(template.subject, context) if template.subject else None
    return rendered_body, rendered_subject


def _result_sent(
    channel_message_id: str | None,
    rendered_subject: str | None,
    rendered_body: str,
):
    """Build the success ActionResult with the standard output
    shape."""
    from src.app.core.workflows.engine import ActionResult

    return ActionResult(
        output={
            "channel_message_id": channel_message_id,
            "rendered_subject": rendered_subject,
            "rendered_body": rendered_body,
        }
    )


def _result_skipped(reason: str, /, **extra: Any):
    from src.app.core.workflows.engine import ActionResult

    output: dict[str, Any] = dict(extra) if extra else {}
    output["skip_reason"] = reason
    return ActionResult(skip_reason=reason, output=output)


def _result_channel_error(reason: str, error_msg: str):
    """Channel transport failed (Slack outage, WhatsApp 24h-window,
    SMS not configured, …). Persist as skipped with the verbatim
    error so the run-history drawer can show it."""
    from src.app.core.workflows.engine import ActionResult

    return ActionResult(
        skip_reason="channel_error",
        output={
            "skip_reason": reason,
            "error": error_msg,
        },
    )


# --- send.email ---------------------------------------------------------


async def _send_email(session, *, run, step_run, node, context):
    recipient, skip = await _resolve_recipient_or_skip(session, run=run, node=node, context=context)
    if skip is not None:
        return _result_skipped(skip)

    template, skip = await _sendable_template(session, run=run, node=node, channel="email")
    if skip is not None:
        return _result_skipped(skip)
    if await _already_sent_today(session, run=run, template=template):
        return _result_skipped("duplicate_today")

    category = _effective_category(template, node)
    gated = await _gate_or_skip(
        session=session,
        run=run,
        node=node,
        recipient=recipient,
        channel="email",
        category=category,
    )
    if gated is not None:
        return gated

    rendered_body, rendered_subject = _render_template(template, context)

    # Step 12 — auto-inject unsubscribe footer when missing on a
    # marketing email send.
    from src.app.core.workflows.compliance import ensure_unsubscribe_link

    rendered_body, footer_injected = await ensure_unsubscribe_link(
        session,
        org_id=run.org_id,
        category=category,
        channel="email",
        body=rendered_body,
    )

    from src.app.shared.email import Email
    from src.app.shared.email.org_sender import resolve_org_sender

    # Org-originated workflow mail flows through the org's own
    # sender identity (SMTP or OAuth) — never the platform Brevo
    # sender. When the org hasn't wired one, skip cleanly (INFO log
    # + skip_reason) so the workflow continues rather than erroring.
    backend = await resolve_org_sender(session, org_id=run.org_id)
    if backend is None:
        logger.info(
            "org_sender_not_configured node=%s run=%s org_id=%s",
            node.get("id"),
            run.id,
            run.org_id,
        )
        return _result_skipped("org_sender_not_configured")

    try:
        await backend.send(
            Email(
                to=recipient,
                subject=rendered_subject or template.name,
                body_text=rendered_body,
                body_html=None,
            )
        )
    except Exception as exc:
        logger.warning(
            "workflows.send.email failed node=%s recipient=%s error=%s",
            node.get("id"),
            recipient,
            exc,
        )
        return _result_channel_error("email_send_failed", str(exc))

    # SMTP-style backends don't return a message id — leave None.
    return _result_sent(None, rendered_subject, rendered_body)


# --- send.whatsapp ------------------------------------------------------


#: WhatsApp numbers are E.164: at most 15 digits; shorter than 8 can't be real.
_WHATSAPP_DIGITS_MIN = 8
_WHATSAPP_DIGITS_MAX = 15


def _is_whatsapp_number(recipient: str) -> bool:
    from src.app.core.integrations.whatsapp.block_list import normalise_phone

    return _WHATSAPP_DIGITS_MIN <= len(normalise_phone(recipient)) <= _WHATSAPP_DIGITS_MAX


def _is_contact_number(run, context: dict[str, Any], recipient: str) -> bool:
    """The step sends to the run's own contact (not the lead owner or a
    typed-in number), so the message belongs in their conversation."""
    from src.app.core.integrations.whatsapp.block_list import normalise_phone

    contact = context.get("contact")
    phone = contact.get("phone") if isinstance(contact, dict) else None
    return (
        run.contact_id is not None
        and isinstance(phone, str)
        and normalise_phone(phone) == normalise_phone(recipient)
    )


async def _send_whatsapp(session, *, run, step_run, node, context):
    recipient, skip = await _resolve_recipient_or_skip(session, run=run, node=node, context=context)
    if skip is not None:
        return _result_skipped(skip)
    if not _is_whatsapp_number(recipient):
        return _result_skipped("invalid_phone")

    template, skip = await _sendable_template(session, run=run, node=node, channel="whatsapp")
    if skip is not None:
        return _result_skipped(skip)

    from src.app.core.conversations.adapters.whatsapp import (
        WhatsAppNotConnected,
        resolve_whatsapp_adapter,
    )

    if await _already_sent_today(session, run=run, template=template):
        return _result_skipped("duplicate_today")

    gated = await _gate_or_skip(
        session=session,
        run=run,
        node=node,
        recipient=recipient,
        channel="whatsapp",
        category=_effective_category(template, node),
    )
    if gated is not None:
        return gated

    values = await _whatsapp_values(session, run=run, template=template, node=node, context=context)
    if _is_contact_number(run, context, recipient):
        return await _send_whatsapp_to_contact(
            session, run=run, step_run=step_run, template=template, values=values
        )

    try:
        adapter = await resolve_whatsapp_adapter(session)
    except WhatsAppNotConnected as exc:
        return _result_channel_error("whatsapp_not_configured", str(exc))

    try:
        # Cloud API only delivers business-initiated messages as
        # approved templates, so send the Meta template with its
        # values as positional params.
        ref, rendered_body = await _send_whatsapp_cloud_template(
            session,
            adapter=adapter,
            run=run,
            template=template,
            values=values,
            recipient=recipient,
        )
    except Exception as exc:
        logger.warning(
            "workflows.send.whatsapp failed node=%s recipient=%s error=%s",
            node.get("id"),
            recipient,
            exc,
        )
        return _result_channel_error("whatsapp_send_failed", str(exc))

    return _result_sent(getattr(ref, "channel_message_id", None), None, rendered_body)


def _appointment_when(appointment: dict[str, Any], tz) -> dict[str, str]:
    """``date`` ("Fri, 5 Dec 2026") and ``time`` ("10:30 AM") of the
    appointment's ``scheduled_at`` in the company's timezone, and
    ``scheduled_at`` itself as "Fri, 5 Dec 2026, 10:30 AM" — a customer
    message never shows the raw ISO timestamp (the seeded appointment
    templates use ``{{ appointment.scheduled_at }}``). ``{}`` when it
    has no readable time."""
    from datetime import datetime

    raw = appointment.get("scheduled_at")
    try:
        when = datetime.fromisoformat(str(raw)).astimezone(tz)
    except (TypeError, ValueError):
        return {}
    date = f"{when:%a}, {when.day} {when:%b %Y}"
    time = f"{when.hour % 12 or 12}:{when:%M %p}"
    return {"date": date, "time": time, "scheduled_at": f"{date}, {time}"}


async def _message_scope(session, *, run, context, texts: list[str]) -> dict[str, Any]:
    """What a WhatsApp step's values are filled from: the run's data plus
    the company (name, support email), the lead owner's name and phone
    (looked up only when one of ``texts`` uses them) and the
    appointment's date and time in the company's timezone."""
    from src.app.core.tenants import data_access as tenants_da
    from src.app.core.workflows.local_time import zone

    org = await tenants_da.get_organization_by_id(session, run.org_id)
    scope: dict[str, Any] = {
        **context,
        "org": (
            {"name": org.name or "", "support_email": getattr(org, "support_email", "") or ""}
            if org is not None
            else {}
        ),
    }
    lead = context.get("lead")
    owner_id = lead.get("assigned_to_id") if isinstance(lead, dict) else None
    if owner_id and any("lead.owner_" in text for text in texts):
        from src.app.core.users import service as users_service

        try:
            owner = await users_service.get_user_by_uuid(session, uuid.UUID(str(owner_id)))
        except ValueError:
            owner = None
        if owner is not None:
            scope["lead"] = {
                **lead,
                "owner_name": owner.full_name or "",
                "owner_phone": owner.phone or "",
            }
    appointment = context.get("appointment")
    if isinstance(appointment, dict):
        tz = zone(org.timezone if org is not None else None)
        scope["appointment"] = {**appointment, **_appointment_when(appointment, tz)}
    return scope


async def _whatsapp_values(session, *, run, template, node, context) -> dict[int, str]:
    """One value per body slot of ``template``: named variables from the
    run's data (:func:`_message_scope`), and each numbered slot from the
    step's map, rendered against the same data. A blank value becomes
    the step's fallback for that slot, else the usual one — Meta refuses
    empty values."""
    from src.app.core.integrations.whatsapp.meta_variables import (
        BLANK_VALUE_FALLBACK,
        resolve_named_body_to_positional_params,
    )
    from src.app.core.templates.variables import resolve as render

    cfg = node.get("config") or {}
    mapped: dict[str, str] = cfg.get("variables") or {}
    fallbacks: dict[str, str] = cfg.get("fallbacks") or {}
    scope = await _message_scope(
        session,
        run=run,
        context=context,
        texts=[template.body_text or "", *map(str, mapped.values())],
    )
    values = resolve_named_body_to_positional_params(
        template.body_text, scope.get("contact"), scope["org"], extra=scope
    )
    for slot, text in mapped.items():
        value = render(str(text), scope, autoescape=False).strip()
        values[int(slot)] = value or str(fallbacks.get(slot) or "").strip() or BLANK_VALUE_FALLBACK
    return values


async def _send_whatsapp_to_contact(session, *, run, step_run, template, values):
    """Send through the contact's WhatsApp conversation, the way the
    inbox and the follow-up auto-send do: block list, approval, variables,
    a message row (so Meta's delivered / read / failed statuses land on
    it), audit. ``values`` are the step's (:func:`_whatsapp_values`).
    The step records the message id for the run history."""
    from src.app.core.conversations import service as conversations_service
    from src.app.core.conversations.adapters.whatsapp import WhatsAppNotConnected
    from src.app.core.conversations.exceptions import TemplateSendRejected
    from src.app.core.conversations.models import ConversationChannel

    try:
        conversation = await conversations_service.start_conversation(
            session, channel=ConversationChannel.whatsapp, contact_id=run.contact_id
        )
        message = await conversations_service.send_template_message(
            session,
            conversation_id=conversation.id,
            user_id=None,
            template_id=template.id,
            variables={str(slot): value for slot, value in values.items()},
            extra_payload={
                "author": "workflow",
                "workflow_id": str(run.workflow_id),
                "workflow_run_id": str(run.id),
            },
        )
    except TemplateSendRejected as exc:
        return _result_skipped(exc.code)
    except WhatsAppNotConnected as exc:
        return _result_channel_error("whatsapp_not_configured", str(exc))
    except Exception as exc:
        # Provider refusal or an unknown outcome — never retried, the
        # message may have gone out.
        logger.warning(
            "workflows.send.whatsapp failed run=%s template=%s error=%s", run.id, template.id, exc
        )
        return _result_channel_error("whatsapp_send_failed", str(exc))

    step_run.payload = {**(step_run.payload or {}), "message_id": str(message.id)}
    result = _result_sent(message.channel_message_id, None, message.text or "")
    result.output["message_id"] = str(message.id)
    return result


async def _send_whatsapp_cloud_template(session, *, adapter, run, template, values, recipient):
    """Send an approved central WA template through the Cloud API with
    the step's ``values`` (:func:`_whatsapp_values`). Returns
    ``(ref, preview)`` where ``preview`` is the Meta body with the
    positional params substituted."""
    from src.app.core.integrations.whatsapp.meta_variables import fill_whatsapp_body
    from src.app.core.templates.service import ensure_wa_extension_row

    wa_template = await ensure_wa_extension_row(session, template=template)
    ref = await adapter.send_template(
        org_id=run.org_id,
        external_id=recipient,
        template_name=wa_template.name,
        language=wa_template.language,
        variables=values,
        header_type=wa_template.header_type,
        header_text=wa_template.header_text,
    )
    preview = fill_whatsapp_body(wa_template.body, values) or f"[template: {wa_template.name}]"
    return ref, preview


# --- send.sms / send.facebook / send.instagram / send.push --------------


def _make_adapter_send(channel_name: str, channel_enum):
    """Factory — the four "shipped via the conversations adapter"
    channels share the same dispatch shape; differences live in
    the channel enum + the friendly error label.
    """

    async def _handler(session, *, run, step_run, node, context):
        recipient, skip = await _resolve_recipient_or_skip(
            session, run=run, node=node, context=context
        )
        if skip is not None:
            return _result_skipped(skip)

        template, skip = await _sendable_template(session, run=run, node=node, channel=channel_name)
        if skip is not None:
            return _result_skipped(skip)
        if await _already_sent_today(session, run=run, template=template):
            return _result_skipped("duplicate_today")

        gated = await _gate_or_skip(
            session=session,
            run=run,
            node=node,
            recipient=recipient,
            channel=channel_name,
            category=_effective_category(template, node),
        )
        if gated is not None:
            return gated

        rendered_body, _ = _render_template(template, context)

        from src.app.core.conversations.registry import (
            ChannelNotRegistered,
        )
        from src.app.core.conversations.registry import (
            resolve as resolve_adapter,
        )

        try:
            adapter = resolve_adapter(channel_enum)
        except ChannelNotRegistered as exc:
            return _result_channel_error(f"{channel_name}_not_configured", str(exc))

        try:
            ref = await adapter.send(
                org_id=run.org_id,
                external_id=recipient,
                text=rendered_body,
                attachments=[],
            )
        except Exception as exc:
            logger.warning(
                "workflows.send.%s failed node=%s recipient=%s error=%s",
                channel_name,
                node.get("id"),
                recipient,
                exc,
            )
            return _result_channel_error(f"{channel_name}_send_failed", str(exc))

        return _result_sent(getattr(ref, "channel_message_id", None), None, rendered_body)

    _handler.__name__ = f"_send_{channel_name}"
    return _handler


# --- send.slack ---------------------------------------------------------


async def _send_slack(session, *, run, step_run, node, context):
    """Slack uses an incoming-webhook URL rather than a channel
    adapter. The node config carries the webhook URL OR a flag
    ``use_org_default`` to look it up from
    ``tbl_integrations.slack_webhook`` (the latter is a future
    enhancement — Step 7 ships the literal-URL path only)."""
    cfg = node.get("config") or {}
    webhook_url = cfg.get("webhook_url")
    if not isinstance(webhook_url, str) or not webhook_url.startswith("https://"):
        return _result_skipped("slack_webhook_missing")

    template, skip = await _load_template(session, run=run, template_id_raw=cfg.get("template_id"))
    if skip is not None:
        return _result_skipped(skip)

    gated = await _gate_or_skip(
        session=session,
        run=run,
        node=node,
        recipient=webhook_url,
        channel="slack",
        category=_effective_category(template, node),
    )
    if gated is not None:
        return gated

    rendered_body, _ = _render_template(template, context)

    from src.app.core.integrations.slack import (
        SlackError,
        post_message,
    )

    try:
        await post_message(
            webhook_url,
            rendered_body,
            idempotency_key=str(step_run.id) if step_run else None,
        )
    except SlackError as exc:
        return _result_channel_error("slack_send_failed", str(exc))

    return _result_sent(None, None, rendered_body)


# --- Registration -------------------------------------------------------


def register() -> None:
    """Register the seven Send handlers into the action registry.
    Idempotent — the registry's ``register_action`` overwrites on
    duplicate so this is safe to call multiple times."""
    # Local import deferred until registration so the
    # conversations enum is available without forcing an import
    # cycle at module import.
    from src.app.core.conversations.models import ConversationChannel

    register_action("send.email", lambda: _send_email, config_model=SendEmailConfig)
    register_action("send.whatsapp", lambda: _send_whatsapp, config_model=SendWhatsAppConfig)
    register_action(
        "send.sms",
        lambda: _make_adapter_send("sms", ConversationChannel.sms),
        config_model=SendPhoneConfig,
    )
    # Saved steps keep running; new live workflows can't add these until
    # a contact can be addressed on the channel / Slack is connected at
    # org level (``tasks/workflow-builder-contract`` D8).
    no_resolver = "There's no way yet to reach a contact on this channel from a workflow."
    register_action(
        "send.facebook",
        lambda: _make_adapter_send("facebook", ConversationChannel.facebook),
        available=False,
        unavailable_reason=no_resolver,
    )
    register_action(
        "send.instagram",
        lambda: _make_adapter_send("instagram", ConversationChannel.instagram),
        available=False,
        unavailable_reason=no_resolver,
    )
    register_action(
        "send.push",
        lambda: _make_adapter_send("push", ConversationChannel.push),
        available=False,
        unavailable_reason=no_resolver,
    )
    register_action(
        "send.slack",
        lambda: _send_slack,
        available=False,
        unavailable_reason="Slack messages need a company-level Slack connection first.",
    )


# Side-effect registration on import. The workflows package init
# imports this module so the registry is populated before the
# engine ever dispatches.
register()


__all__ = ["SEND_STEP_CHANNELS", "register", "send_blocker"]
