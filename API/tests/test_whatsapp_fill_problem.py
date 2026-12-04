"""WhatsApp fill rule (tasks/update-status-refresh Step 1).

`whatsapp_fill_problem` decides whether a template can be sent with every
parameter Meta expects filled from the contact / org alone — the follow-up
auto-send types no values. Pure function, no database.
"""

from __future__ import annotations

import pytest

from src.app.core.conversations.service import is_whatsapp_fillable
from src.app.core.integrations.whatsapp.meta_variables import (
    numbered_slots,
    whatsapp_fill_problem,
)


def _problem(
    named_body="Hello {{contact.full_name}}",
    *,
    components=None,
    header_type=None,
    header_text=None,
    meta_body_slots=None,
):
    return whatsapp_fill_problem(
        named_body=named_body,
        components=components,
        header_type=header_type,
        header_text=header_text,
        meta_body_slots=meta_body_slots,
        is_fillable=is_whatsapp_fillable,
    )


def _buttons(*buttons):
    return [{"type": "BODY", "text": "Hi"}, {"type": "BUTTONS", "buttons": list(buttons)}]


@pytest.mark.parametrize(
    "named_body",
    [
        "Hello {{contact.full_name}} from {{org.name}}",
        "Your city: {{ contact.custom_data.city }}",
        "Static text, no variables",
    ],
)
def test_contact_org_and_custom_field_variables_fill_themselves(named_body):
    assert _problem(named_body) is None


@pytest.mark.parametrize(
    "named_body",
    [
        "Hello {{1}}",
        "Hello {{ 2 }}",
        "Your owner is {{lead.owner_name}}",
        "Hi {{customer_name}}",
    ],
)
def test_numbered_slots_and_unknown_variables_need_values(named_body):
    assert _problem(named_body) is not None


@pytest.mark.parametrize(("meta_slots", "fills"), [(2, False), (1, True), (None, True)])
def test_metas_slot_count_must_match_the_named_body(meta_slots, fills):
    assert (_problem(meta_body_slots=meta_slots) is None) is fills


@pytest.mark.parametrize(
    ("header_type", "header_text"),
    [
        ("IMAGE", None),
        ("DOCUMENT", None),
        ("TEXT", "Hi {{1}}"),
        ("TEXT", "Hi {{contact.full_name}}"),
    ],
)
def test_media_headers_and_header_variables_need_values(header_type, header_text):
    assert _problem(header_type=header_type, header_text=header_text) is not None


def test_a_plain_text_header_fills():
    assert _problem(header_type="TEXT", header_text="Monthly sale is live") is None


@pytest.mark.parametrize(
    "components",
    [
        _buttons({"type": "URL", "text": "Track", "url": "https://x.example/{{1}}"}),
        _buttons({"type": "OTP", "otp_type": "COPY_CODE"}),
        _buttons({"type": "COPY_CODE", "example": "SAVE10"}),
        _buttons({"type": "FLOW", "text": "Book"}),
        [{"type": "HEADER", "format": "VIDEO"}, {"type": "BODY", "text": "Hi"}],
        [{"type": "BODY", "text": "Hi"}, {"type": "CAROUSEL", "cards": []}],
    ],
)
def test_parameterised_buttons_media_and_extra_components_need_values(components):
    assert _problem(components=components) is not None


def test_static_buttons_and_footer_fill():
    components = [
        {"type": "HEADER", "format": "TEXT", "text": "Welcome"},
        {"type": "BODY", "text": "Hi"},
        {"type": "FOOTER", "text": "Reply STOP to opt out"},
        {
            "type": "BUTTONS",
            "buttons": [
                {"type": "QUICK_REPLY", "text": "Yes"},
                {"type": "PHONE_NUMBER", "text": "Call", "phone_number": "+919000000001"},
                {"type": "URL", "text": "Site", "url": "https://x.example/menu"},
            ],
        },
    ]
    assert _problem(components=components) is None


# --- a workflow step maps numbered slots itself --------------------------------


def test_numbered_slots_fill_when_the_sender_maps_them():
    def problem(named_body, meta_slots=None):
        return whatsapp_fill_problem(
            named_body=named_body,
            components=None,
            header_type=None,
            header_text=None,
            meta_body_slots=meta_slots,
            is_fillable=is_whatsapp_fillable,
            numbered_ok=True,
        )

    assert problem("Hello {{1}}, welcome to {{2}}", meta_slots=2) is None
    assert problem("Hello {{1}} and {{1}} again", meta_slots=1) is None
    assert problem("Hello {{1}}", meta_slots=2) is not None


def test_numbered_slots_are_listed_once_in_number_order():
    assert numbered_slots("{{10}} {{ 2 }} {{1}} {{2}} {{contact.full_name}}") == ["1", "2", "10"]
    assert numbered_slots(None) == []
