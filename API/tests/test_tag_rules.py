"""lead-tag-nurture Step 7 — form tag rules (`leads.tag_rules`).

Pure rule tests plus the org-spelling snap, the widget's answer
extraction and the subscription endpoint's service.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from src.app.core.embed.schemas import EmbedSubmission
from src.app.core.embed.submissions import _form_answers
from src.app.core.integrations import service as integrations_service
from src.app.core.leads import tag_rules
from src.app.core.leads.schemas import TagRules


def _rules(**kwargs) -> TagRules:
    return TagRules.model_validate(kwargs)


SERVICE_CHOICE = {
    "question_key": "service",
    "mode": "choice",
    "choices": [
        {"answer": "Website Dev", "tags": ["Website Development"]},
        {"answer": "Video Editing", "tags": []},
    ],
}
NEED_KEYWORDS = {
    "question_key": "need",
    "mode": "keywords",
    "keywords": [
        {"words": ["website", "web site"], "tags": ["Website Development"]},
        {"words": ["app", "android"], "tags": ["Mobile App Development"]},
    ],
    "fallback_tags": ["Needs review"],
}


def test_fixed_and_choice_tags_combine_in_order():
    rules = _rules(fixed=["Meta Campaign"], answers=[SERVICE_CHOICE])
    tags = tag_rules.resolve_intake_tags(rules, {"service": ["Website Dev"]})
    assert tags == ["Meta Campaign", "Website Development"]


def test_choice_matches_meta_key_or_text_and_empty_row_uses_the_option():
    rules = _rules(answers=[SERVICE_CHOICE])
    assert tag_rules.resolve_intake_tags(rules, {"service": ["website_dev"]}) == [
        "Website Development"
    ]
    assert tag_rules.resolve_intake_tags(rules, {"service": ["video_editing"]}) == ["Video Editing"]


def test_unmapped_choice_and_several_ticks_each_become_tags():
    rules = _rules(answers=[SERVICE_CHOICE])
    tags = tag_rules.resolve_intake_tags(rules, {"service": ["SEO", "Website Dev"]})
    assert tags == ["SEO", "Website Development"]


def test_keywords_match_whole_words_any_case():
    rules = _rules(answers=[NEED_KEYWORDS])
    assert tag_rules.resolve_intake_tags(rules, {"need": ["Need a WEBSITE + android app"]}) == [
        "Website Development",
        "Mobile App Development",
    ]
    # "app" inside "whatsapp" is not the word "app" → fallback.
    assert tag_rules.resolve_intake_tags(rules, {"need": ["a whatsapp bot"]}) == ["Needs review"]


def test_missing_answer_adds_nothing_and_invalid_tags_are_dropped():
    rules = _rules(answers=[NEED_KEYWORDS, {"question_key": "x", "mode": "choice"}])
    assert tag_rules.resolve_intake_tags(rules, {"need": ["  "]}) == []
    long_answer = "x" * 70  # unmapped choice → too long for a tag
    assert tag_rules.resolve_intake_tags(rules, {"x": [long_answer]}) == []


def test_rules_reject_unknown_keys_and_a_bad_mode():
    with pytest.raises(ValidationError):
        TagRules.model_validate({"fixed": [], "colour": "red"})
    with pytest.raises(ValidationError):
        TagRules.model_validate({"answers": [{"question_key": "q", "mode": "regex"}]})


def test_unreadable_stored_rules_are_ignored():
    assert tag_rules.parse_rules({"answers": "nope"}) is None
    assert tag_rules.parse_rules({}) is None
    assert tag_rules.parse_rules(None) is None


@pytest.mark.asyncio
async def test_tags_snap_to_the_org_spelling(monkeypatch):
    async def _known(_session, *, org_id):
        return [("Website Development", 4), ("VIP", 1)]

    monkeypatch.setattr(tag_rules.contacts_service, "list_contact_tags", _known)
    rules = _rules(fixed=["website development", "vip", "New One"])
    tags = await tag_rules.intake_tags(object(), org_id=uuid.uuid4(), rules=rules, answers={})
    assert tags == ["Website Development", "VIP", "New One"]


def test_widget_answers_and_public_tags_are_ignored():
    payload = EmbedSubmission.model_validate(
        {
            "full_name": "Rahul",
            "interest": "Website",
            "custom_data": {"services": ["SEO", "App"], "budget": ""},
            "tags": ["Injected"],
        }
    )
    assert not hasattr(payload, "tags")
    assert _form_answers(payload) == {"interest": ["Website"], "services": ["SEO", "App"]}


@pytest.mark.asyncio
async def test_tag_rules_update_404s_outside_the_org(monkeypatch):
    async def _missing(*_a, **_k):
        return None

    monkeypatch.setattr(integrations_service._da, "get_subscription_by_id", _missing)
    with pytest.raises(HTTPException) as exc:
        await integrations_service.update_subscription_tag_rules(
            object(), subscription_id=uuid.uuid4(), rules=TagRules()
        )
    assert exc.value.status_code == 404


def test_widget_config_update_carries_tag_rules():
    from src.app.core.embed.schemas import WidgetConfigDocument, WidgetConfigUpdate

    patch = WidgetConfigUpdate.model_validate({"tag_rules": {"fixed": ["Website Form"]}})
    assert patch.model_dump(exclude_unset=True)["tag_rules"]["fixed"] == ["Website Form"]
    merged = WidgetConfigDocument().model_dump(mode="json")
    merged.update(patch.model_dump(exclude_unset=True))
    assert WidgetConfigDocument.model_validate(merged).tag_rules.fixed == ["Website Form"]
