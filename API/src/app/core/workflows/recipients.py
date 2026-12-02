"""Recipient resolver registry for workflow Send actions.

A Send node carries ``config.recipient`` which is either a plain
string identifying the resolver (``"contact.email"``) or a dict
``{"kind": "custom", ...config}`` for resolvers that need their
own config. Resolvers read params via :func:`_recipient_params`,
which returns ``{}`` for the string form so ``.get(...)`` works
uniformly across both shapes.

Four built-in resolvers, each keyed by string:

  * ``contact.email`` / ``contact.phone`` — pulls from the run's
    ``contact_id``-linked Contact row. The Step-4 engine
    pre-hydrates the contact into ``context['contact']`` so the
    resolver hits the dict first + falls back to a DB lookup when
    the dict is missing (e.g. when contact_id was set but the
    contact has been deleted since enrolment).
  * ``user.email`` — looks up a user by id. The node config can
    supply ``user_id``; otherwise we fall back to the workflow's
    creator (``workflow.created_by_user_id``).
  * ``lead.owner`` — pulls the assigned user off the lead row + then
    that user's email or phone per ``config.method``.
  * ``custom`` — walks ``config.path`` as a dot-path against the
    trigger payload. Depth-capped at 10 segments + each segment
    limited to a 64-char identifier so a pathological config can't
    chew through memory.

Resolvers return ``None`` when the address can't be derived — the
calling Send handler then ``ActionResult(skip_reason='recipient_not_found')``
so the operator sees the failure on Step 19's run-history view.

The registry is the same shape as
:mod:`core.conversations.registry` — module-level dict, lookup by
string, raise :class:`UnknownResolver` when the key is unknown so a
typo in the workflow node config doesn't silently send nowhere.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.workflows.actions import ActionConfig, UserId

logger = logging.getLogger(__name__)


# Hard caps to defend against pathological custom-resolver configs.
_MAX_PATH_DEPTH = 10
_MAX_SEGMENT_LEN = 64
#: A literal phone number in E.164 form (``+919876543210``).
_E164 = re.compile(r"\+[1-9]\d{7,14}")
_MAX_RESOLVED_LEN = 320  # email's RFC 5321 max is 254; pad for phones / URLs.


class UserRef(ActionConfig):
    """ "Which user" for a step (``tasks/workflow-builder-contract`` D12):
    the run's lead owner or contact owner, the workflow's creator, or a
    picked person. Resolved live at run time (:func:`resolve_user_ref`)
    and always an active member of the run's org."""

    kind: Literal["lead_owner", "contact_owner", "workflow_creator", "user"]
    user_id: UserId | None = None

    @model_validator(mode="after")
    def _person_needs_an_id(self) -> UserRef:
        if self.kind == "user" and self.user_id is None:
            raise ValueError("pick the person")
        return self


class UnknownResolver(Exception):
    """Raised when the resolver kind isn't in the registry. The
    Send handler catches this + returns ``ActionResult(skip_reason=
    'unknown_resolver')`` so the run-history view shows the typo."""

    def __init__(self, name: str) -> None:
        super().__init__(f"unknown recipient resolver {name!r}")
        self.name = name


#: Resolver signature — coroutine returning the address string or None.
Resolver = Callable[..., Awaitable[str | None]]


_resolvers: dict[str, Resolver] = {}


def register_resolver(name: str, resolver: Resolver) -> None:
    """Idempotent on ``(name, resolver)`` — re-registering the same
    pair is a no-op so side-effect imports don't double-add."""
    existing = _resolvers.get(name)
    if existing is resolver:
        return
    _resolvers[name] = resolver


def is_registered(name: str) -> bool:
    return name in _resolvers


def list_registered() -> list[str]:
    return sorted(_resolvers.keys())


async def resolve(
    name: str,
    session: AsyncSession,
    *,
    run,
    node: dict[str, Any],
    context: dict[str, Any],
) -> str | None:
    """Look up + invoke a resolver. Raises :class:`UnknownResolver`
    for unregistered names — the Send handler catches + maps to a
    skipped step."""
    fn = _resolvers.get(name)
    if fn is None:
        raise UnknownResolver(name)
    return await fn(session, run=run, node=node, context=context)


# --- Built-in resolvers --------------------------------------------------


def _recipient_params(node: dict[str, Any]) -> dict[str, Any]:
    """Normalise ``node.config.recipient`` to a params dict.

    The UI writes ``recipient`` in one of two shapes:
      * plain string — kind only, no extra params (``"lead.owner"``)
      * dict — kind + resolver params (``{"kind": "lead.owner", "method": "email"}``)

    Resolvers only care about the params half. Return ``{}`` for the
    string form so ``params.get("method", "email")`` works uniformly.
    """
    raw = (node.get("config") or {}).get("recipient")
    if isinstance(raw, dict):
        return raw
    return {}


async def _contact_email(
    session: AsyncSession,
    *,
    run,
    node: dict[str, Any],
    context: dict[str, Any],
) -> str | None:
    """Read ``contact.email`` from the hydrated context dict first
    (set by the engine in ``_build_handler_context``); fall back
    to a direct lookup by ``run.contact_id`` so deleted-contact
    edge cases surface cleanly."""
    contact = context.get("contact")
    if isinstance(contact, dict):
        email = contact.get("email")
        if isinstance(email, str) and email.strip():
            return _trim(email)
    if run is not None and run.contact_id is not None:
        return await _lookup_contact_field(session, run.contact_id, "email")
    return None


async def _contact_phone(
    session: AsyncSession,
    *,
    run,
    node: dict[str, Any],
    context: dict[str, Any],
) -> str | None:
    contact = context.get("contact")
    if isinstance(contact, dict):
        phone = contact.get("phone")
        if isinstance(phone, str) and phone.strip():
            return _trim(phone)
    if run is not None and run.contact_id is not None:
        return await _lookup_contact_field(session, run.contact_id, "phone")
    return None


async def _user_email(
    session: AsyncSession,
    *,
    run,
    node: dict[str, Any],
    context: dict[str, Any],
) -> str | None:
    """Look up the email of a user. The node config can supply an
    explicit ``user_id`` (for "notify deal owner" patterns);
    otherwise we fall back to the workflow's creator."""
    params = _recipient_params(node)
    user_id_raw = params.get("user_id")
    user_uuid: uuid.UUID | None = _coerce_uuid(user_id_raw)

    # Fall back to the workflow creator.
    if user_uuid is None and run is not None:
        user_uuid = await _workflow_creator(session, run)

    if user_uuid is None or run is None:
        return None
    return await _lookup_member_field(
        session, org_id=run.org_id, user_uuid=user_uuid, field="email"
    )


async def _lead_owner(
    session: AsyncSession,
    *,
    run,
    node: dict[str, Any],
    context: dict[str, Any],
) -> str | None:
    """Resolve the lead's assigned user, then that user's email or
    phone per ``config.method`` (defaults to ``email``).

    Resolution order:
      1. ``trigger_payload.lead.assigned_to_id`` snapshot (event-triggered
         runs like ``lead.assigned`` embed it).
      2. ``trigger_payload.lead_id`` / ``trigger_payload.lead.id`` → DB
         lookup on ``tbl_leads.assigned_to_id``.
      3. ``run.contact_id`` → most-recent lead for that contact →
         ``assigned_to_id``. This is the fallback for schedule-triggered
         runs that carry a contact but no lead snapshot.
    """
    params = _recipient_params(node)
    method = params.get("method", "email")
    if method not in ("email", "phone"):
        return None

    # 1) Assignee snapshot embedded by the event publisher.
    trigger_payload = context.get("trigger_payload") or {}
    lead = trigger_payload.get("lead") if isinstance(trigger_payload, dict) else None
    assignee_id = lead.get("assigned_to_id") if isinstance(lead, dict) else None
    user_uuid = _coerce_uuid(assignee_id)

    # 2) lead_id fallback → DB lookup.
    if user_uuid is None:
        lead_id_raw = None
        if isinstance(trigger_payload, dict):
            lead_id_raw = trigger_payload.get("lead_id")
            if lead_id_raw is None and isinstance(lead, dict):
                lead_id_raw = lead.get("id")
        lead_uuid = _coerce_uuid(lead_id_raw)
        if lead_uuid is not None:
            user_uuid = await _lookup_lead_owner(session, lead_uuid)

    # 3) contact fallback → most-recent lead for the run's contact.
    # Covers schedule-triggered runs bound to a contact_id.
    if user_uuid is None and run is not None and run.contact_id is not None:
        user_uuid = await _lookup_lead_owner_by_contact(session, run.contact_id)

    if user_uuid is None or run is None:
        return None
    return await _lookup_member_field(
        session,
        org_id=run.org_id,
        user_uuid=user_uuid,
        field="email" if method == "email" else "phone",
    )


async def _custom(
    session: AsyncSession,
    *,
    run,
    node: dict[str, Any],
    context: dict[str, Any],
) -> str | None:
    """Walk a dot-path against the trigger payload, or return a
    literal email / E.164 phone number.

    Reads the value from two places to accommodate both config
    shapes the UI writes:

      * dict-form ``config.recipient = {"kind": "custom", "path": "..."}``
      * string-form ``config.recipient = "custom"`` paired with a
        sibling ``config.recipient_custom = "..."`` — the send-editor
        component stores the free-text there.

    A value that contains ``@`` and no path separators is treated as
    a literal address; anything else is walked as a dot-path against
    ``trigger_payload``. Depth-capped so a pathological
    ``"a.b.c.d.e.f.g..."`` config can't bog the worker down."""
    params = _recipient_params(node)
    raw_value = params.get("path")
    if not isinstance(raw_value, str) or not raw_value:
        cfg = node.get("config") or {}
        raw_value = cfg.get("recipient_custom")
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    value = raw_value.strip()

    # Literal email — no dot walk. Bare emails contain "@" and don't
    # look like dotted paths ("first.last@example.com" is treated as
    # a literal because it contains @, even though it has dots).
    if "@" in value or _E164.fullmatch(value):
        return _trim(value)

    segments = value.split(".")
    if len(segments) > _MAX_PATH_DEPTH:
        logger.warning(
            "recipients._custom path too deep depth=%d cap=%d",
            len(segments),
            _MAX_PATH_DEPTH,
        )
        return None
    if any(len(s) > _MAX_SEGMENT_LEN for s in segments):
        return None

    payload = context.get("trigger_payload") or {}
    cursor: Any = payload
    for segment in segments:
        if not isinstance(cursor, dict) or segment not in cursor:
            return None
        cursor = cursor[segment]
    if isinstance(cursor, str) and cursor.strip():
        return _trim(cursor)
    return None


# --- "Which user" (D12) ----------------------------------------------------


async def resolve_user_ref(
    session: AsyncSession, *, run, ref: Any, context: dict[str, Any]
) -> tuple[uuid.UUID | None, str | None]:
    """The person a :class:`UserRef` names for this run, read live —
    ``(user, None)``, or ``(None, reason)`` when there's nobody to pick:
    no lead / contact on the run, a record without an owner, or someone
    who isn't an active member of the run's org. Never falls back to
    someone else."""
    from src.app.core.users import data_access as users_da

    kind = ref.get("kind") if isinstance(ref, dict) else None
    user_uuid: uuid.UUID | None = None
    if kind == "user":
        user_uuid = _coerce_uuid(ref.get("user_id"))
        if user_uuid is None:
            return None, "no_user_picked"
    elif kind == "workflow_creator":
        user_uuid = await _workflow_creator(session, run)
        if user_uuid is None:
            return None, "workflow_has_no_creator"
    elif kind == "lead_owner":
        lead_id = _run_lead_id(run, context)
        if lead_id is None:
            return None, "no_lead"
        user_uuid = await _lookup_lead_owner(session, lead_id)
        if user_uuid is None:
            return None, "lead_has_no_owner"
    elif kind == "contact_owner":
        contact_id = getattr(run, "contact_id", None)
        if contact_id is None:
            return None, "no_contact"
        user_uuid = await _lookup_contact_owner(session, contact_id)
        if user_uuid is None:
            return None, "contact_has_no_owner"
    else:
        return None, "no_user_picked"
    if not await users_da.filter_active_member_uuids(
        session, org_id=run.org_id, user_uuids=[user_uuid]
    ):
        return None, "not_an_active_member"
    return user_uuid, None


def _run_lead_id(run, context: dict[str, Any]) -> uuid.UUID | None:
    """The run's lead: its record when it's a lead run, else the lead
    the trigger event named."""
    if getattr(run, "entity_type", None) == "lead" and getattr(run, "entity_id", None):
        return run.entity_id
    payload = context.get("trigger_payload") or {}
    lead = payload.get("lead")
    return _coerce_uuid(
        payload.get("lead_id") or (lead.get("id") if isinstance(lead, dict) else None)
    )


async def _workflow_creator(session: AsyncSession, run) -> uuid.UUID | None:
    from src.app.core.workflows import data_access as _wf_da

    workflow = await _wf_da.get_workflow(session, org_id=run.org_id, workflow_id=run.workflow_id)
    return workflow.created_by_user_id if workflow is not None else None


async def _lookup_contact_owner(session: AsyncSession, contact_id: uuid.UUID) -> uuid.UUID | None:
    from src.app.core.contacts import data_access as contacts_da

    contact = await contacts_da.get_contact(session, contact_id)
    owner = getattr(contact, "assigned_to_id", None) if contact is not None else None
    return owner if isinstance(owner, uuid.UUID) else None


# --- DB-backed fallback lookups -----------------------------------------


async def _lookup_contact_field(
    session: AsyncSession,
    contact_id: uuid.UUID,
    field: str,
) -> str | None:
    from src.app.core.contacts.models import Contact

    column = getattr(Contact, field, None)
    if column is None:
        return None
    result = await session.execute(select(column).where(Contact.id == contact_id))
    value = result.scalar_one_or_none()
    if isinstance(value, str) and value.strip():
        return _trim(value)
    return None


async def _lookup_member_field(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_uuid: uuid.UUID,
    field: Literal["email", "phone"],
) -> str | None:
    """Email / phone of an active member of the run's org. Users aren't
    org-scoped rows, so a user id from config or a trigger payload —
    someone in another org, or who has left — resolves to nothing
    (``tasks/workflow-builder-contract`` D4)."""
    from src.app.core.users import data_access as users_da

    if not await users_da.filter_active_member_uuids(
        session, org_id=org_id, user_uuids=[user_uuid]
    ):
        return None
    user = await users_da.get_user_by_uuid(session, user_uuid)
    value = getattr(user, field) if user is not None else None
    if isinstance(value, str) and value.strip():
        return _trim(value)
    return None


async def _lookup_lead_owner(session: AsyncSession, lead_id: uuid.UUID) -> uuid.UUID | None:
    from src.app.core.leads.models import Lead

    result = await session.execute(select(Lead.assigned_to_id).where(Lead.id == lead_id))
    value = result.scalar_one_or_none()
    return value if isinstance(value, uuid.UUID) else None


async def _lookup_lead_owner_by_contact(
    session: AsyncSession, contact_id: uuid.UUID
) -> uuid.UUID | None:
    """Fallback owner lookup used when the run has no lead in its
    trigger_payload (schedule-triggered runs) but is bound to a
    contact. Returns the ``assigned_to_id`` of the contact's most
    recent lead that actually has an assignee — a contact with 3
    leads (2 unassigned, 1 assigned) still resolves to the
    assigned one rather than returning None."""
    from src.app.core.leads.models import Lead

    result = await session.execute(
        select(Lead.assigned_to_id)
        .where(Lead.contact_id == contact_id)
        .where(Lead.assigned_to_id.is_not(None))
        .order_by(Lead.id.desc())
        .limit(1)
    )
    value = result.scalar_one_or_none()
    return value if isinstance(value, uuid.UUID) else None


# --- Helpers -------------------------------------------------------------


def _coerce_uuid(raw: Any) -> uuid.UUID | None:
    if raw is None:
        return None
    if isinstance(raw, uuid.UUID):
        return raw
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError):
        return None


def _trim(value: str) -> str:
    """Normalise + cap to defend against pathological inputs."""
    trimmed = value.strip()
    if len(trimmed) > _MAX_RESOLVED_LEN:
        return trimmed[:_MAX_RESOLVED_LEN]
    return trimmed


# Register built-ins on import. Idempotent.
register_resolver("contact.email", _contact_email)
register_resolver("contact.phone", _contact_phone)
register_resolver("user.email", _user_email)
register_resolver("lead.owner", _lead_owner)
register_resolver("custom", _custom)


__all__ = [
    "Resolver",
    "UnknownResolver",
    "UserRef",
    "is_registered",
    "list_registered",
    "register_resolver",
    "resolve",
    "resolve_user_ref",
]
