"""The four ready-made sequences and their email templates
(``tasks/workflow-sequences`` Steps 11-12). Pure data + graph builder —
no DB — shared by the new-org seeder, the gallery clone and the
existing-org upgrade migration.

Templates are found per org by ``seed_key`` (never by name, so a
same-named template someone else created is never picked up). Copy is
vertical-agnostic: ``{{contact.first_name}}`` / ``{{org.name}}`` only
(``{{invoice.number}}`` on invoice reminders — never an amount: the
payload is a snapshot and part-payments would make it wrong).

Every sequence step after the first waits "N days later at 10:00" in the
org's timezone, so customers get messages at a sensible hour whatever
time they joined.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

SEND_AT = "10:00"


@dataclass(frozen=True, slots=True)
class TemplateSeed:
    seed_key: str
    name: str
    subject: str
    body: str
    category: str  # "marketing" | "transactional"


@dataclass(frozen=True, slots=True)
class SequenceSeed:
    gallery_id: str
    name: str
    description: str
    category: str
    trigger_event_type: str
    trigger_conditions: dict[str, Any] | None
    re_enrollment_rule: str
    is_marketing: bool
    stop_rules: tuple[str, ...]
    goal_label: str
    #: ``(wait, template seed_key)`` per touch; ``wait`` is the Wait
    #: step's config before the send.
    touches: tuple[tuple[dict[str, Any], str], ...]


def _days_at(days: int) -> dict[str, Any]:
    return {"mode": "days_at_time", "days": days, "at_time": SEND_AT}


_SIGN_OFF = "\n\nBest wishes,\nThe {{org.name}} team"

TEMPLATES: tuple[TemplateSeed, ...] = (
    # --- New Customer Welcome ------------------------------------------
    TemplateSeed(
        "seq.welcome.day0",
        "Welcome sequence — welcome",
        "Welcome to {{org.name}}, {{contact.first_name}}",
        "Hi {{contact.first_name}},\n\nThank you for choosing {{org.name}} — we're glad to have "
        "you with us.\n\nOver the next few weeks we'll send a few short notes to help you get "
        "the most out of working with us. If you need anything in the meantime, just reply to "
        "this email." + _SIGN_OFF,
        "marketing",
    ),
    TemplateSeed(
        "seq.welcome.day1",
        "Welcome sequence — getting started",
        "Getting started with {{org.name}}",
        "Hi {{contact.first_name}},\n\nHere's how to get started:\n\n"
        "• Keep this email handy — replying to it reaches our team directly.\n"
        "• Tell us how you prefer to be contacted, and when.\n"
        "• Let us know if anything about your order or service isn't clear.\n\n"
        "We're here to help." + _SIGN_OFF,
        "marketing",
    ),
    TemplateSeed(
        "seq.welcome.day3",
        "Welcome sequence — tips",
        "A few tips from {{org.name}}",
        "Hi {{contact.first_name}},\n\nA few things our customers find useful:\n\n"
        "• Ask us before you need something urgently — we can usually plan ahead.\n"
        "• Share feedback any time; we read every reply.\n"
        "• Follow up with us if something doesn't feel right. We'd rather hear early.\n"
        + _SIGN_OFF,
        "marketing",
    ),
    TemplateSeed(
        "seq.welcome.day7",
        "Welcome sequence — how's it going",
        "How's everything going, {{contact.first_name}}?",
        "Hi {{contact.first_name}},\n\nIt's been a week since you joined {{org.name}}. How is "
        "everything going so far?\n\nIf there's anything we could do better, or a question we "
        "haven't answered, just reply — a real person will get back to you." + _SIGN_OFF,
        "marketing",
    ),
    TemplateSeed(
        "seq.welcome.day30",
        "Welcome sequence — review request",
        "Would you share your experience with {{org.name}}?",
        "Hi {{contact.first_name}},\n\nThank you for your first month with {{org.name}}. If "
        "you've been happy with us, a short review would mean a lot and helps others find us.\n\n"
        "If something wasn't right, please reply instead — we'd like the chance to fix it."
        + _SIGN_OFF,
        "marketing",
    ),
    # --- New Lead Nurture ----------------------------------------------
    TemplateSeed(
        "seq.nurture.day1",
        "Lead nurture — following up",
        "Following up on your enquiry, {{contact.first_name}}",
        "Hi {{contact.first_name}},\n\nThanks again for getting in touch with {{org.name}}. "
        "I wanted to check you have everything you need to decide.\n\nIs there a good time for "
        "a quick call? Just reply with what suits you." + _SIGN_OFF,
        "marketing",
    ),
    TemplateSeed(
        "seq.nurture.day3",
        "Lead nurture — how we can help",
        "How {{org.name}} can help",
        "Hi {{contact.first_name}},\n\nCustomers usually come to us wanting something done "
        "well, on time, without surprises. That's what we focus on.\n\nIf you tell us a little "
        "more about what you're looking for, we'll suggest the best next step." + _SIGN_OFF,
        "marketing",
    ),
    TemplateSeed(
        "seq.nurture.day7",
        "Lead nurture — still interested?",
        "Still interested, {{contact.first_name}}?",
        "Hi {{contact.first_name}},\n\nI don't want to keep filling your inbox. If you're "
        "still interested, reply and we'll pick up from where we left off. If now isn't the "
        "right time, no problem at all — we're here whenever you're ready." + _SIGN_OFF,
        "marketing",
    ),
    # --- Stale Lead Recovery -------------------------------------------
    TemplateSeed(
        "seq.stale.day60",
        "Stale lead — checking in",
        "Checking in from {{org.name}}",
        "Hi {{contact.first_name}},\n\nIt's been a while since we last spoke. Has anything "
        "changed with what you were looking for?\n\nIf you'd like to pick things up again, just "
        "reply and we'll get straight back to you." + _SIGN_OFF,
        "marketing",
    ),
    TemplateSeed(
        "seq.stale.day90",
        "Stale lead — last note",
        "Should we close your enquiry, {{contact.first_name}}?",
        "Hi {{contact.first_name}},\n\nWe haven't heard back, so we'll close your enquiry for "
        "now. If you'd still like our help, reply to this email at any time and we'll reopen it."
        + _SIGN_OFF,
        "marketing",
    ),
    # --- Invoice Payment Reminders -------------------------------------
    TemplateSeed(
        "seq.invoice.day14",
        "Invoice reminder — second reminder",
        "Reminder: invoice {{invoice.number}} is overdue",
        "Hi {{contact.first_name}},\n\nThis is a friendly reminder that invoice "
        "{{invoice.number}} is now overdue.\n\nIf you've already paid, thank you — please ignore "
        "this email. If something's holding up payment, reply and we'll help sort it out."
        + _SIGN_OFF,
        "transactional",
    ),
    TemplateSeed(
        "seq.invoice.day30",
        "Invoice reminder — final reminder",
        "Final reminder: invoice {{invoice.number}}",
        "Hi {{contact.first_name}},\n\nInvoice {{invoice.number}} is still unpaid. Please "
        "arrange payment as soon as you can, or reply to let us know if there's a problem we can "
        "help with.\n\nIf you've paid in the last few days, thank you — please ignore this "
        "reminder." + _SIGN_OFF,
        "transactional",
    ),
)

TEMPLATES_BY_KEY: dict[str, TemplateSeed] = {t.seed_key: t for t in TEMPLATES}

SEQUENCES: tuple[SequenceSeed, ...] = (
    SequenceSeed(
        gallery_id="customer.welcome_30d",
        name="New Customer Welcome (5-touch over 30 days)",
        description=(
            "Welcome a new customer, then send tips, a check-in and a review request over 30 "
            "days — each at 10:00 their time."
        ),
        category="Customer onboarding",
        trigger_event_type="invoice.paid",
        trigger_conditions=None,
        re_enrollment_rule="once",
        is_marketing=True,
        stop_rules=(),
        goal_label="Customer onboarded",
        touches=(
            # 1 hour after payment, so it doesn't land with the receipt.
            (
                {"mode": "duration", "amount": 1, "unit": "hours", "delay_seconds": 3600},
                "seq.welcome.day0",
            ),
            (_days_at(1), "seq.welcome.day1"),
            (_days_at(2), "seq.welcome.day3"),
            (_days_at(4), "seq.welcome.day7"),
            (_days_at(23), "seq.welcome.day30"),
        ),
    ),
    SequenceSeed(
        gallery_id="lead.new_nurture",
        name="New Lead Nurture (day 1 / 3 / 7)",
        description=(
            "Follow up a new lead on days 1, 3 and 7 at 10:00. Stops when the lead is won or "
            "lost, replies, or books a meeting."
        ),
        category="Sales",
        trigger_event_type="lead.created",
        trigger_conditions={"path": "source", "op": "neq", "value": "bulk_import"},
        re_enrollment_rule="once",
        is_marketing=True,
        stop_rules=("lead_won", "lead_lost", "replied", "meeting_booked"),
        goal_label="Nurture finished",
        touches=(
            (_days_at(1), "seq.nurture.day1"),
            (_days_at(2), "seq.nurture.day3"),
            (_days_at(4), "seq.nurture.day7"),
        ),
    ),
    SequenceSeed(
        gallery_id="lead.stale_recovery",
        name="Stale Lead Recovery (day 60 / 90)",
        description=(
            "Two last check-ins for a lead with no activity (the Lead Stale 30d preset sends the "
            "first). Stops if the lead is worked on, won, lost, or replies."
        ),
        category="Sales",
        trigger_event_type="lead.stale_30d",
        trigger_conditions=None,
        re_enrollment_rule="once",
        is_marketing=True,
        stop_rules=("lead_won", "lead_lost", "replied", "lead_worked"),
        goal_label="Recovery finished",
        touches=(
            (_days_at(30), "seq.stale.day60"),
            (_days_at(30), "seq.stale.day90"),
        ),
    ),
    SequenceSeed(
        gallery_id="invoice.payment_reminders",
        name="Invoice Payment Reminders (day 14 / 30)",
        description=(
            "Second and final reminders for an overdue invoice (the Invoice Overdue 7d preset "
            "sends the first). Stops as soon as the invoice is paid or voided."
        ),
        category="Quotes & invoices",
        trigger_event_type="invoice.overdue_7d",
        trigger_conditions=None,
        # Each overdue invoice gets its own reminders.
        re_enrollment_rule="never",
        is_marketing=False,
        stop_rules=("invoice_paid",),
        goal_label="Reminders sent",
        touches=(
            (_days_at(7), "seq.invoice.day14"),
            (_days_at(16), "seq.invoice.day30"),
        ),
    ),
)

SEQUENCES_BY_GALLERY_ID: dict[str, SequenceSeed] = {s.gallery_id: s for s in SEQUENCES}

_PLACEHOLDER = re.compile(r"{{\s*([\w.]+)\s*}}")


def template_variables(seed: TemplateSeed) -> list[str]:
    """Variables a seeded template uses, for its ``variables`` column."""
    return sorted(set(_PLACEHOLDER.findall(f"{seed.subject} {seed.body}")))


def free_name(name: str, taken: set[str]) -> str:
    """``name``, or ``name (2)``, ``(3)``, … — never an existing template's
    (lower-cased) name, so a seed never adopts someone else's template."""
    candidate, n = name, 2
    while candidate.lower() in taken:
        candidate, n = f"{name} ({n})", n + 1
    return candidate


def build_graph(seq: SequenceSeed, template_ids: dict[str, str]) -> tuple[dict[str, Any], str]:
    """``(graph, goal_node_id)`` for ``seq``. Send steps get the org's
    template id for their seed key, or none (the step then needs a
    template picked before going live). Node ids are stable per sequence."""
    prefix = seq.gallery_id.replace(".", "-")
    nodes: list[dict[str, Any]] = [
        {
            "id": f"{prefix}-trigger",
            "type": "trigger",
            "position": {"x": 240, "y": 80},
            "config": {
                "label": "Trigger",
                "event_type": seq.trigger_event_type,
                "re_enrollment_rule": seq.re_enrollment_rule,
                "conditions": seq.trigger_conditions,
            },
        }
    ]
    edges: list[dict[str, Any]] = []
    previous = nodes[0]["id"]
    y = 80
    for index, (wait, seed_key) in enumerate(seq.touches, start=1):
        wait_id = f"{prefix}-wait-{index}"
        send_id = f"{prefix}-send-{index}"
        send_config: dict[str, Any] = {
            "label": TEMPLATES_BY_KEY[seed_key].name,
            "recipient": "contact.email",
        }
        if seed_key in template_ids:
            send_config["template_id"] = template_ids[seed_key]
        y += 120
        nodes.append(
            {
                "id": wait_id,
                "type": "flow_control.wait",
                "position": {"x": 240, "y": y},
                "config": {"label": "Wait", **wait},
            }
        )
        y += 120
        nodes.append(
            {
                "id": send_id,
                "type": "send.email",
                "position": {"x": 240, "y": y},
                "config": send_config,
            }
        )
        edges.append({"id": f"{wait_id}-in", "source": previous, "target": wait_id, "label": None})
        edges.append({"id": f"{send_id}-in", "source": wait_id, "target": send_id, "label": None})
        previous = send_id
    goal_id = f"{prefix}-goal"
    nodes.append(
        {
            "id": goal_id,
            "type": "flow_control.goal",
            "position": {"x": 240, "y": y + 120},
            "config": {"label": seq.goal_label, "name": seq.goal_label},
        }
    )
    edges.append({"id": f"{goal_id}-in", "source": previous, "target": goal_id, "label": None})
    return {"nodes": nodes, "edges": edges}, goal_id


__all__ = [
    "SEQUENCES",
    "SEQUENCES_BY_GALLERY_ID",
    "TEMPLATES",
    "TEMPLATES_BY_KEY",
    "SequenceSeed",
    "TemplateSeed",
    "build_graph",
    "free_name",
    "template_variables",
]
