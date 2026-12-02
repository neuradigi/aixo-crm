"""Chat bots on email — rendering, reply matching, send path (pure, no DB).

Email has no native buttons: choices go out as signed reply links,
a Media Button file rides as an attachment, and the reply threads on
the conversation's latest email with a ``Re:`` subject.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.app.core.chatbots.email_render import EmailChoice, render_bot_email
from src.app.core.chatbots.nodes import _shared
from src.app.core.conversations.models import ConversationChannel

# --- Rendering --------------------------------------------------------------


def test_render_choices_as_numbered_links_and_buttons() -> None:
    rendered = render_bot_email(
        "Pick one:",
        [
            EmailChoice(label="Yes", url="https://api.test/r/a"),
            EmailChoice(label="No", url="https://api.test/r/b"),
        ],
    )
    assert "1. Yes\n   https://api.test/r/a" in rendered.text
    assert "2. No\n   https://api.test/r/b" in rendered.text
    assert 'href="https://api.test/r/a"' in rendered.html
    assert ">Yes</a>" in rendered.html
    assert "reply to this email" in rendered.text


def test_render_escapes_once_after_variable_escaping() -> None:
    """``render_variables`` already HTML-escaped substituted values on
    the email channel — the HTML part must not double-escape them."""
    rendered = render_bot_email("Hi Tom &amp; Jerry <3")
    assert rendered.text == "Hi Tom & Jerry <3"
    assert "Hi Tom &amp; Jerry &lt;3" in rendered.html
    assert "&amp;amp;" not in rendered.html


def test_render_groups_list_rows_under_sections() -> None:
    rendered = render_bot_email(
        "How can we help?",
        [
            EmailChoice(label="Pricing", url="u1", description="Plans from ₹499", section="Sales"),
            EmailChoice(label="Help", url="u2", section="Support"),
        ],
    )
    assert "Sales\n1. Pricing — Plans from ₹499" in rendered.text
    assert "Support\n2. Help" in rendered.text
    assert "Plans from ₹499</div>" in rendered.html


def test_render_plain_message_has_no_choice_hint() -> None:
    rendered = render_bot_email("Thanks, we'll be in touch.")
    assert rendered.text == "Thanks, we'll be in touch."
    assert "reply to this email" not in rendered.text


# --- Reply matching ---------------------------------------------------------


def _ctx(channel: str, reply: str) -> SimpleNamespace:
    return SimpleNamespace(run_context={"channel": channel, "last_inbound_text": reply})


def test_email_reply_matches_on_first_line_only() -> None:
    reply = "\n  Yes please \n\nOn Tue, the bot wrote:\n> 1. Yes\n> 2. No"
    assert _shared.reply_text_for_matching(_ctx("email", reply)) == "Yes please"


def test_whatsapp_reply_is_matched_whole() -> None:
    assert _shared.reply_text_for_matching(_ctx("whatsapp", "Yes\nplease")) == "Yes\nplease"


# --- send_email author guard ------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authors",
    [
        {},
        {"chatbot_run_id": uuid.uuid4(), "sender_user_id": uuid.uuid4()},
        {"chatbot_run_id": uuid.uuid4(), "ai_assistant_id": uuid.uuid4()},
    ],
)
async def test_send_email_requires_exactly_one_author(authors: dict) -> None:
    from src.app.core.conversations.adapters.email import send_email

    with pytest.raises(HTTPException) as exc:
        await send_email(
            None,  # type: ignore[arg-type]  # guard fires before any DB access
            org_id=uuid.uuid4(),
            contact_id=uuid.uuid4(),
            subject="s",
            body_text="b",
            **authors,
        )
    assert exc.value.status_code == 400


# --- Send path --------------------------------------------------------------


@pytest.fixture
def email_send(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Stub the signed-URL mint, thread lookup, storage and send_email;
    record what ``send_email`` was called with."""
    import config
    from src.app.core.chatbots import signed_reply_urls
    from src.app.core.conversations import data_access as conversations_dal
    from src.app.core.conversations.adapters import email as email_adapter
    from src.app.shared import storage

    calls: dict = {"links": []}
    anchor_id = uuid.uuid4()

    async def _generate(_session: object, **kwargs: object) -> SimpleNamespace:
        calls["links"].append(kwargs)
        return SimpleNamespace(url=f"/r/sig-{kwargs['button_id']}")

    async def _anchor(_session: object, _conversation_id: uuid.UUID) -> SimpleNamespace:
        return SimpleNamespace(id=anchor_id, payload={"subject": "Question about pricing"})

    async def _send_email(_session: object, **kwargs: object) -> SimpleNamespace:
        calls["send"] = kwargs
        return SimpleNamespace(message=SimpleNamespace(id=uuid.uuid4()))

    class _Storage:
        async def get(self, key: str) -> bytes:
            calls["storage_key"] = key
            return b"\x89PNG"

    monkeypatch.setattr(config, "API_BASE_URL", "https://api.test/")
    monkeypatch.setattr(signed_reply_urls, "generate", _generate)
    monkeypatch.setattr(conversations_dal, "get_last_threadable_message", _anchor)
    monkeypatch.setattr(email_adapter, "send_email", _send_email)
    monkeypatch.setattr(storage, "get_storage", lambda: _Storage())
    calls["anchor_id"] = anchor_id
    return calls


def _email_conversation() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        contact_id=uuid.uuid4(),
        channel=ConversationChannel.email,
    )


@pytest.mark.asyncio
async def test_buttons_on_email_send_reply_links_and_attachment(email_send: dict) -> None:
    from src.app.core.chatbots.channel_bridge import send_bot_interactive_buttons

    conversation = _email_conversation()
    run_id = uuid.uuid4()
    media = {
        "type": "image",
        "file_key": f"{conversation.org_id}/chatbots/media/a.png",
        "filename": "flat photo.png",
        "mime_type": "image/png",
    }
    out = await send_bot_interactive_buttons(
        None,  # type: ignore[arg-type]  # every DB touch is stubbed
        conversation=conversation,
        run_id=run_id,
        node_id="n1",
        body_text="Interested?",
        buttons=[{"id": "yes", "title": "Yes"}, {"id": "no", "title": "No"}],
        header_media=media,
    )

    sent = email_send["send"]
    assert sent["chatbot_run_id"] == run_id
    assert sent["ai_assistant_id"] is None
    assert sent["subject"] == "Re: Question about pricing"
    assert sent["in_reply_to_message_id"] == email_send["anchor_id"]
    assert 'href="https://api.test/r/sig-yes"' in sent["body_html"]
    assert "https://api.test/r/sig-no" in sent["body_text"]
    assert [link["button_label"] for link in email_send["links"]] == ["Yes", "No"]
    assert all(
        link["channel"] == "email" and link["node_id"] == "n1" for link in email_send["links"]
    )
    (attachment,) = sent["attachments"]
    assert attachment.filename == "flat_photo.png"
    assert attachment.data == b"\x89PNG"
    assert out["send_kind"] == "interactive_buttons"


@pytest.mark.asyncio
async def test_list_on_email_groups_rows_by_section(email_send: dict) -> None:
    from src.app.core.chatbots.channel_bridge import send_bot_interactive_list

    await send_bot_interactive_list(
        None,  # type: ignore[arg-type]
        conversation=_email_conversation(),
        run_id=uuid.uuid4(),
        node_id="n2",
        body_text="How can we help?",
        button_text="Choose",
        sections=[
            {"title": "Sales", "rows": [{"id": "a", "title": "Pricing", "description": "Plans"}]},
            {"title": "Support", "rows": [{"id": "b", "title": "Help"}]},
        ],
    )
    body = email_send["send"]["body_text"]
    assert "Sales\n1. Pricing — Plans" in body
    assert "Support\n2. Help" in body


@pytest.mark.asyncio
async def test_ai_assistant_email_reply_is_authored_by_the_assistant(email_send: dict) -> None:
    from src.app.core.chatbots.channel_bridge import send_bot_email

    assistant_id = uuid.uuid4()
    await send_bot_email(
        None,  # type: ignore[arg-type]
        conversation=_email_conversation(),
        body="Happy to help!",
        ai_assistant_id=assistant_id,
    )
    assert email_send["send"]["ai_assistant_id"] == assistant_id
    assert email_send["send"]["chatbot_run_id"] is None


# --- Trigger subscription ---------------------------------------------------


def test_matcher_listens_to_email_and_whatsapp(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.core.chatbots import trigger_matcher
    from src.app.core.events.event_catalog import (
        EMAIL_MESSAGE_RECEIVED,
        WHATSAPP_MESSAGE_RECEIVED,
    )

    subscribed: list[str] = []
    monkeypatch.setattr(
        trigger_matcher.events_bus, "subscribe", lambda event, _fn: subscribed.append(event)
    )
    trigger_matcher.register_bus_subscribers()
    assert subscribed == [WHATSAPP_MESSAGE_RECEIVED, EMAIL_MESSAGE_RECEIVED]


# --- Inbound reply cleanup --------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "12 MG Road\nPune\n\nOn Tue, 2 Dec 2026 Bot <bot@x.com> wrote:\n> Your address?",
            "12 MG Road\nPune",
        ),
        (
            "Asha Rao\n\nOn Tue, 2 Dec 2026 at 15:04, AIXO Bot <bot@x.com>\nwrote:\n> Name?",
            "Asha Rao",
        ),
        ("Yes\n\n-----Original Message-----\nFrom: Bot\nSubject: Hi", "Yes"),
        ("Sounds good\n--\nAsha Rao | Sales\n+91 90000 00001", "Sounds good"),
        ("Book Friday\n\nSent from my iPhone", "Book Friday"),
        ("Call me\n________________________________\nFrom: Bot <bot@x.com>\nSent: Tue", "Call me"),
        ("> quoted only\n> nothing new", ""),
    ],
)
def test_email_reply_text_keeps_only_the_new_answer(body: str, expected: str) -> None:
    from src.app.core.chatbots.email_reply import email_reply_text

    assert email_reply_text(body) == expected


def test_matcher_strips_email_but_not_whatsapp_text() -> None:
    from src.app.core.chatbots.trigger_matcher import _inbound_text

    body = "pricing please\n\nOn Mon, Bot wrote:\n> demo"
    assert _inbound_text("email", body) == "pricing please"
    assert _inbound_text("whatsapp", body) == body
    assert _inbound_text("email", None) is None
