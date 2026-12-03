"""Form tag rules — the tags an inbound form gives the person behind a lead.

Used by every form channel (Meta / Google lead forms through
``integrations.lead_intake``, the website widget through
``embed.submissions``) before the lead is created, so ``lead.tagged``
starts the right nurture. Never fails a lead: a rule that yields an
invalid tag drops it with a warning.

``resolve_intake_tags`` is pure. ``intake_tags`` adds the one read it
needs — the org's tag list, so a tag is spelt the way the org already
spells it.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.contacts import service as contacts_service
from src.app.core.contacts.schemas import CONTACT_TAG_COUNT_MAX, TagName
from src.app.core.leads.schemas import AnswerTagRule, TagRules

logger = logging.getLogger(__name__)

_tag = TypeAdapter(TagName)
_NOT_ALNUM = re.compile(r"[^0-9a-z]+")


def normalise(text: str) -> str:
    """Lower-case words only — "Website Development", "website_development"
    and "WEBSITE-development" are one value. Meta may send a choice's key
    or its text; both normalise alike."""
    return " ".join(_NOT_ALNUM.sub(" ", text.lower()).split())


def parse_rules(raw: Any) -> TagRules | None:
    """Stored rules, or None when there are none or they no longer parse
    (logged — a stale rule never fails a lead)."""
    if not raw:
        return None
    try:
        return TagRules.model_validate(raw)
    except ValidationError:
        logger.warning("tag_rules.unreadable rules ignored: %r", raw)
        return None


def resolve_intake_tags(rules: TagRules, answers: Mapping[str, Sequence[str]]) -> list[str]:
    """The tags ``rules`` give a submission with these ``answers``
    (question key → the values picked / typed). Fixed tags first, then
    each answer rule's, de-duplicated, capped at the contact tag limit."""
    tags: list[str] = list(rules.fixed)
    for rule in rules.answers:
        given = [a.strip() for a in answers.get(rule.question_key, ()) if a and a.strip()]
        if not given:
            continue
        if rule.mode == "choice":
            tags.extend(_choice_tags(rule, given))
        else:
            tags.extend(_keyword_tags(rule, given))
    return _valid_unique(tags)


async def intake_tags(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    rules: TagRules | None,
    answers: Mapping[str, Sequence[str]],
) -> list[str]:
    """:func:`resolve_intake_tags`, each tag snapped to the org's existing
    spelling (one read of the tag list)."""
    if rules is None:
        return []
    tags = resolve_intake_tags(rules, answers)
    if not tags:
        return []
    known: dict[str, str] = {}
    for existing, _count in await contacts_service.list_contact_tags(session, org_id=org_id):
        known.setdefault(normalise(existing), existing)
    return list(dict.fromkeys(known.get(normalise(tag), tag) for tag in tags))


def _choice_tags(rule: AnswerTagRule, given: list[str]) -> list[str]:
    rows = {normalise(row.answer): row for row in rule.choices}
    out: list[str] = []
    for answer in given:
        row = rows.get(normalise(answer))
        if row is None:
            out.append(answer)
        else:
            out.extend(row.tags or [row.answer])
    return out


def _keyword_tags(rule: AnswerTagRule, given: list[str]) -> list[str]:
    text = " ".join(given).lower()
    out: list[str] = []
    for row in rule.keywords:
        if any(_has_word(text, word) for word in row.words):
            out.extend(row.tags)
    return out or list(rule.fallback_tags)


def _has_word(text: str, word: str) -> bool:
    """``word`` (or phrase) as whole words — "app" matches "mobile app",
    not "whatsapp"."""
    pattern = rf"(?<![0-9a-z]){re.escape(word.lower())}(?![0-9a-z])"
    return re.search(pattern, text) is not None


def _valid_unique(tags: list[str]) -> list[str]:
    out: list[str] = []
    for raw in tags:
        try:
            tag = _tag.validate_python(raw)
        except ValidationError:
            logger.warning("tag_rules.invalid_tag dropped: %r", raw)
            continue
        if tag not in out:
            out.append(tag)
    return out[:CONTACT_TAG_COUNT_MAX]


__all__ = ["intake_tags", "normalise", "parse_rules", "resolve_intake_tags"]
