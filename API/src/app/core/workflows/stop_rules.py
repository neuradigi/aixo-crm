"""Stop rules — "Stop this sequence when…" (``tasks/workflow-sequences`` D).

A workflow lists rule keys in ``tbl_workflows.stop_rules``. Each rule is
a fixed option — never free text, never a ``custom.*`` event (the public
ingest endpoint can publish those). Rules about a lead or an invoice only
make sense for workflows triggered by that kind of record; contact rules
(replied, bounced, meeting booked) fit any workflow.

A run started by a ``lead.*`` / ``invoice.*`` event records that record
as its entity (``entity_type`` / ``entity_id``), so "lead lost" stops
only that lead's runs (owner decision O1). Pure: no DB.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal

ENTITY_LEAD = "lead"
ENTITY_INVOICE = "invoice"

#: Prefix of ``tbl_workflow_runs.end_reason`` for a run a stop rule ended,
#: e.g. ``stop:lead_lost``. Such runs still count as enrolled for "once".
STOP_REASON_PREFIX = "stop:"

MAX_RULES = 8

#: Trigger event prefix → (entity type, payload key holding its id).
_ENTITY_BY_PREFIX: dict[str, tuple[str, str]] = {
    "lead.": (ENTITY_LEAD, "lead_id"),
    "invoice.": (ENTITY_INVOICE, "invoice_id"),
}


@dataclass(frozen=True, slots=True)
class StopRule:
    """One "stop when" option.

    * ``events`` — event types that trigger it (empty = checked from the
      record's state before each send only).
    * ``entity`` — the record kind the workflow's trigger must be about,
      or ``None`` for contact rules allowed on any workflow.
    * ``outcome`` — how the ended run is counted.
    """

    key: str
    label: str
    events: frozenset[str]
    entity: str | None
    outcome: Literal["goal_reached", "stopped"]


RULES: dict[str, StopRule] = {
    rule.key: rule
    for rule in (
        StopRule(
            "lead_won", "Lead won", frozenset({"lead.converted"}), ENTITY_LEAD, "goal_reached"
        ),
        StopRule("lead_lost", "Lead lost", frozenset({"lead.lost"}), ENTITY_LEAD, "stopped"),
        StopRule("lead_worked", "Lead worked on", frozenset(), ENTITY_LEAD, "stopped"),
        StopRule(
            "meeting_booked",
            "Meeting booked",
            frozenset({"appointment.booked"}),
            None,
            "goal_reached",
        ),
        StopRule(
            "invoice_paid",
            "Invoice paid",
            frozenset({"invoice.paid"}),
            ENTITY_INVOICE,
            "goal_reached",
        ),
        StopRule(
            "replied",
            "Replied",
            frozenset({"whatsapp.message_received", "email.replied"}),
            None,
            "stopped",
        ),
        StopRule("email_bounced", "Email bounced", frozenset({"email.bounced"}), None, "stopped"),
    )
}


class InvalidStopRules(ValueError):
    """The stop rules don't fit the workflow. The message is shown to the user."""


def trigger_entity(event_type: str | None) -> str | None:
    """The record kind a trigger event is about (``lead`` / ``invoice``),
    or ``None``."""
    for prefix, (entity, _) in _ENTITY_BY_PREFIX.items():
        if event_type and event_type.startswith(prefix):
            return entity
    return None


def entity_ref(event_type: str | None, payload: dict[str, Any]) -> tuple[str, uuid.UUID] | None:
    """``(entity_type, id)`` a run started by ``event_type`` is about,
    read from the core event's payload. ``None`` for any other event
    (incl. ``custom.*``) or a missing / malformed id. The caller still
    checks the record exists in the run's org."""
    for prefix, (entity, key) in _ENTITY_BY_PREFIX.items():
        if event_type and event_type.startswith(prefix):
            try:
                return entity, uuid.UUID(str(payload.get(key)))
            except (ValueError, TypeError):
                return None
    return None


def validate(rules: list[str], *, trigger_event_type: str | None) -> list[str]:
    """Check ``rules`` against the workflow's trigger. Returns them
    de-duplicated in a stable order; raises :class:`InvalidStopRules`."""
    unknown = [key for key in rules if key not in RULES]
    if unknown:
        raise InvalidStopRules(f"unknown stop rule '{unknown[0]}'")
    keys = list(dict.fromkeys(rules))
    if len(keys) > MAX_RULES:
        raise InvalidStopRules(f"at most {MAX_RULES} stop rules")
    entity = trigger_entity(trigger_event_type)
    for key in keys:
        rule = RULES[key]
        if rule.entity is not None and rule.entity != entity:
            raise InvalidStopRules(
                f"'{rule.label}' only works when the workflow starts from a {rule.entity} event"
            )
        if trigger_event_type in rule.events:
            raise InvalidStopRules(f"'{rule.label}' is the event that starts this workflow")
    return keys


__all__ = [
    "ENTITY_INVOICE",
    "ENTITY_LEAD",
    "MAX_RULES",
    "RULES",
    "STOP_REASON_PREFIX",
    "InvalidStopRules",
    "StopRule",
    "entity_ref",
    "trigger_entity",
    "validate",
]
