"""Named ↔ positional variable conversion for Meta WhatsApp templates.

Our CRM lets operators author templates with **named, dot-scoped
variables** — ``{{contact.first_name}}``, ``{{org.name}}`` — because
that's the natural way marketing people think and because the same
tag renders across Email / SMS / WA via the shared variable registry.

Meta's WhatsApp Business API, however, only accepts **positional**
placeholders in the template body:

    Hi {{1}} 🪔, welcome to {{2}}!

Named tags with dots (``{{contact.first_name}}``) are rejected at
``/message_templates`` submit with the generic ``INVALID_FORMAT``.

This module bridges the two worlds:

  * :func:`convert_to_positional` — parse the CRM body, deduplicate
    variables in order of first appearance, rewrite the body with
    ``{{1}}`` / ``{{2}}`` / ... and return the ordered list of
    original CRM names so the caller can reverse the mapping later.

  * :func:`sample_examples` — resolve each named variable to a
    friendly sample string that Meta's reviewer sees during approval.
    Backed by a small in-module context of realistic Indian names /
    orgs so the sample looks legitimate to a Meta approver.

  * :func:`convert_all_components` — wraps ``convert_to_positional``
    over every text-bearing component (HEADER text, BODY, BUTTONS URL
    dynamic suffix). Returns the transformed components list + the
    per-component list of param names so the send-time renderer can
    populate Meta's parameter arrays.

No state persisted here — every call is deterministic against the
input text, so we can re-run at submit-time and re-run at send-time
and always agree on positional indexes.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

# Same regex the preview pane + variable-picker use. Dot-scoped names
# (e.g. ``contact.first_name``) and plain single-word names
# (``first_name``) both match. Positional placeholders like ``{{1}}``
# match too but are excluded from conversion — see the digit-only
# short-circuit inside ``convert_to_positional``.
_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_.]*)\s*\}\}")

# A numbered slot (``{{1}}``) in a body. No nested quantifiers, so a
# crafted body can't make it backtrack.
_NUMBERED_SLOT_RE = re.compile(r"\{\{\s*(\d+)\s*\}\}")

# What a send puts in a slot whose value comes out blank — Meta refuses
# an empty parameter.
BLANK_VALUE_FALLBACK = "Customer"

# Template parts a send can fill with no one typing a value: anything
# else (carousel, limited-time offer…) carries its own parameters.
_AUTO_FILL_COMPONENTS = frozenset({"HEADER", "BODY", "FOOTER", "BUTTONS"})
# Buttons that take no send-time parameter (a URL only when static).
_STATIC_BUTTON_TYPES = frozenset({"QUICK_REPLY", "PHONE_NUMBER", "URL"})

# Small sample context — Meta shows these to human reviewers in the
# template's preview during approval. Names / orgs picked to look
# plausible for our target market (India SMB CRMs). If the operator
# uses a variable we don't have a sample for, we fall back to a
# placeholder derived from the tag itself so Meta still gets a value.
_SAMPLE_CONTEXT: dict[str, str] = {
    "contact.first_name": "Ajay",
    "contact.last_name": "Gogane",
    "contact.full_name": "Ajay Gogane",
    "contact.email": "ajay@example.com",
    "contact.phone": "+919876543210",
    "first_name": "Ajay",
    "last_name": "Gogane",
    "full_name": "Ajay Gogane",
    "org.name": "Neuradigi",
    "org.support_email": "support@neuradigi.com",
    "org.support_phone": "+918000000000",
    "org.address": "42 MG Road, Bengaluru",
    "org.website": "https://neuradigi.com",
    "user.full_name": "Ajay Gogane",
    "user.email": "ajay@neuradigi.com",
    "user.role": "Owner",
    "appointment.scheduled_at": "Mon, 15 Jul · 11:00 AM",
    "appointment.location": "Neuradigi Office, Bengaluru",
    "appointment.notes": "Please bring the RFP document.",
    "invoice.id": "INV-2026-0421",
    "invoice.total_amount": "₹45,000",
    "invoice.currency": "INR",
    "invoice.due_date": "30 Jul 2026",
    "invoice.pdf_url": "https://neuradigi.com/invoices/0421.pdf",
    "lead.source": "Website",
    "lead.status": "Qualified",
    "lead.score": "78",
    "lead.estimated_value": "₹45,000",
    "lead.owner_name": "Ajay Gogane",
    "quote.id": "Q-2026-1042",
    "quote.total_amount": "₹45,000",
    "quote.currency": "INR",
    "quote.expires_at": "12 Jul 2026",
    "quote.pdf_url": "https://neuradigi.com/quotes/1042.pdf",
}


def convert_to_positional(text: str) -> tuple[str, list[str]]:
    """Rewrite ``text`` with positional placeholders and return the
    ordered param name list.

    Rules:

    * ``{{1}}`` / ``{{2}}`` / ... (already positional) pass through
      unchanged and are NOT added to the param name list — the
      operator opted out of the CRM's named model on purpose.
    * Named variables are numbered in order of first appearance. A
      variable used twice keeps the same positional index (Meta
      allows this — repeat parameters reference the same slot).
    * Whitespace inside the braces is trimmed so ``{{ contact.first_name }}``
      matches ``{{contact.first_name}}``.

    Examples::

        >>> convert_to_positional("Hi {{contact.first_name}}, ...")
        ('Hi {{1}}, ...', ['contact.first_name'])

        >>> convert_to_positional("{{a.b}} {{c.d}} {{a.b}}")
        ('{{1}} {{2}} {{1}}', ['a.b', 'c.d'])

        >>> convert_to_positional("Static text — no vars")
        ('Static text — no vars', [])
    """
    if not text:
        return text, []

    names_in_order: list[str] = []
    seen: dict[str, int] = {}

    def _sub(match: re.Match[str]) -> str:
        tag = match.group(1)
        # Already positional — leave it alone. Doesn't consume a slot
        # in our name list because we don't manage it.
        if tag.isdigit():
            return match.group(0)
        if tag not in seen:
            seen[tag] = len(names_in_order) + 1
            names_in_order.append(tag)
        return "{{" + str(seen[tag]) + "}}"

    return _VAR_RE.sub(_sub, text), names_in_order


def fill_whatsapp_body(body: str | None, values: dict[int, str]) -> str:
    """The text a recipient actually received: ``body`` with each
    ``{{n}}`` replaced by its value. A body still in the CRM's named
    form (``Hi {{contact.first_name}}``) is numbered first, the same way
    a send numbers its parameters, so it fills too instead of reaching
    the chat with raw placeholders."""
    text, _ = convert_to_positional(body or "")
    for index, value in values.items():
        text = text.replace("{{" + str(index) + "}}", value)
    return text


def sample_examples(param_names: list[str]) -> list[str]:
    """Given a list of CRM variable names (in positional order),
    return the sample values Meta's reviewer sees.

    Falls back to a title-cased version of the tag's tail segment
    when the sample context has no entry — e.g. an unknown
    ``{{custom.deal_size}}`` becomes ``"Deal Size"``. Ensures Meta
    never sees an empty example (which would trigger its own
    ``INVALID_FORMAT``).
    """
    out: list[str] = []
    for name in param_names:
        sample = _SAMPLE_CONTEXT.get(name)
        if sample is None:
            tail = name.rsplit(".", 1)[-1]
            sample = tail.replace("_", " ").title() or "Sample"
        out.append(sample)
    return out


def convert_all_components(
    components: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Walk every text-bearing component in ``components`` and rewrite
    it to positional. Returns:

    * The new components list — safe to send to Meta as-is. HEADER
      TEXT + BODY get their ``text`` rewritten; each also gets an
      ``example`` sibling attached (Meta requires examples for any
      component that carries positional placeholders).
    * A mapping ``{"body": [...], "header": [...]}`` of param names
      per component so the send-time renderer can substitute real
      values.

    Idempotent on already-positional inputs — the digit-only
    short-circuit inside ``convert_to_positional`` skips them and
    returns an empty name list, so re-conversion is a no-op.
    """
    out: list[dict[str, Any]] = []
    mapping: dict[str, list[str]] = {}

    for comp in components:
        c = dict(comp)  # shallow copy — never mutate the caller's dict
        ctype = str(c.get("type", "")).upper()

        if ctype == "BODY" and isinstance(c.get("text"), str):
            new_text, names = convert_to_positional(c["text"])
            c["text"] = new_text
            if names:
                c["example"] = {"body_text": [sample_examples(names)]}
                mapping["body"] = names

        elif ctype == "HEADER" and c.get("format") == "TEXT":
            if isinstance(c.get("text"), str):
                new_text, names = convert_to_positional(c["text"])
                c["text"] = new_text
                if names:
                    c["example"] = {"header_text": sample_examples(names)}
                    mapping["header"] = names

        # FOOTER + BUTTONS have their own rules — footer text is
        # static (Meta forbids variables), buttons take fixed URL/
        # phone_number literals (dynamic-URL buttons are a separate
        # feature we haven't wired). Leave them untouched.

        out.append(c)

    return out, mapping


def extract_named_body(components: list[dict[str, Any]] | None) -> str | None:
    """Return the BODY component's text from a Meta ``components`` list.

    The CRM stores the operator-authored (named-variable) body in
    ``body_components`` at Meta-submit time and the positional-converted
    copy in the top-level ``body`` column. Send-time variable
    resolution has to re-derive positional params from the ORIGINAL
    named body — this helper pulls that string out.
    """
    if not isinstance(components, list):
        return None
    for comp in components:
        if not isinstance(comp, dict):
            continue
        if str(comp.get("type") or "").upper() == "BODY":
            text = comp.get("text")
            if isinstance(text, str) and text.strip():
                return text
    return None


def _resolve_dotted_path(context: dict[str, Any], path: str) -> Any:
    """Walk a dot-scoped path (``contact.first_name``) through a nested
    dict. Returns ``None`` for any missing segment."""
    cur: Any = context
    for segment in path.split("."):
        if not isinstance(cur, dict) or segment not in cur:
            return None
        cur = cur[segment]
    return cur


def resolve_named_body_to_positional_params(
    named_body: str | None,
    contact_data: dict[str, Any] | None,
    org_data: dict[str, Any] | None,
    *,
    fallback: str = BLANK_VALUE_FALLBACK,
    extra: dict[str, Any] | None = None,
) -> dict[int, str]:
    """Convert a CRM named body into Meta positional params.

    Given the operator-authored body (with ``{{contact.full_name}}``
    style variables), a flat contact dict, and a flat org dict, return
    ``{1: "Ajay", 2: "..."}`` — one entry per positional slot in the
    order the variables first appear. ``extra`` adds more namespaces
    (a workflow run's ``lead``, ``appointment``…).

    Blank resolutions fall back to ``fallback`` because Meta rejects
    empty positional params outright.
    Returns ``{}`` when the body has no named variables.
    """
    if not named_body:
        return {}
    _, param_names = convert_to_positional(named_body)
    if not param_names:
        return {}
    context: dict[str, Any] = {
        **(extra or {}),
        "contact": contact_data or {},
        "org": org_data or {},
    }
    resolved: dict[int, str] = {}
    for idx, name in enumerate(param_names, start=1):
        value = _resolve_dotted_path(context, name)
        text = "" if value is None else str(value)
        resolved[idx] = text if text.strip() else fallback
    return resolved


def numbered_slots(body: str | None) -> list[str]:
    """The numbered slots (``{{1}}``, ``{{2}}``) in ``body``, unique and
    in number order: ``["1", "2"]``."""
    found = {match.group(1) for match in _NUMBERED_SLOT_RE.finditer(body or "")}
    return sorted(found, key=int)


def whatsapp_fill_problem(
    *,
    named_body: str,
    components: list[dict[str, Any]] | None,
    header_type: str | None,
    header_text: str | None,
    meta_body_slots: int | None,
    is_fillable: Callable[[str], bool],
    numbered_ok: bool = False,
) -> str | None:
    """Why a WhatsApp template can't be sent with every parameter filled
    automatically, or None when it can.

    A send with no typed-in values (follow-up auto-send) fills body
    parameters from the named CRM variables in ``named_body`` (the
    library's body) and nothing else. So a numbered slot, a named
    variable ``is_fillable`` rejects, a media header, a header variable,
    a button that takes a parameter, or any component beyond header /
    body / footer / buttons each leave Meta short of a value.
    ``numbered_ok`` — the sender maps each numbered slot to a value
    itself (a workflow send step), so those don't count.

    ``components`` is Meta's stored copy when known, else the authored
    one; ``meta_body_slots`` is the number of body slots Meta's copy has
    (None when Meta's copy isn't known) and must match the named body.
    """
    numbered = numbered_slots(named_body)
    if numbered and not numbered_ok:
        return "numbered body slot"
    _, names = convert_to_positional(named_body)
    for name in names:
        if not is_fillable(name):
            return f"variable {name!r} is not filled automatically"
    if meta_body_slots is not None and meta_body_slots != len(names) + len(numbered):
        return "Meta's copy expects a different number of body values"
    if header_type and header_type.upper() != "TEXT":
        return "media header"
    if header_text and "{{" in header_text:
        return "header variable"
    for component in components or []:
        if not isinstance(component, dict):
            continue
        ctype = str(component.get("type") or "").upper()
        if ctype not in _AUTO_FILL_COMPONENTS:
            return f"{ctype.lower() or 'unknown'} component"
        if ctype == "HEADER":
            if str(component.get("format") or "TEXT").upper() != "TEXT":
                return "media header"
            if "{{" in str(component.get("text") or ""):
                return "header variable"
        elif ctype == "BUTTONS":
            for button in component.get("buttons") or []:
                if not isinstance(button, dict):
                    continue
                btype = str(button.get("type") or "").upper()
                if btype not in _STATIC_BUTTON_TYPES:
                    return f"{btype.lower() or 'unknown'} button"
                if btype == "URL" and "{{" in str(button.get("url") or ""):
                    return "dynamic URL button"
    return None


__all__ = [
    "BLANK_VALUE_FALLBACK",
    "convert_all_components",
    "convert_to_positional",
    "extract_named_body",
    "fill_whatsapp_body",
    "numbered_slots",
    "resolve_named_body_to_positional_params",
    "sample_examples",
    "whatsapp_fill_problem",
]
