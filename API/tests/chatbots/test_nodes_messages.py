"""Message-node handler tests — pure Python, no DB / live send.

Covers the sync validation + reply-matching paths. Real WA send +
outbound-Message persistence + WA-window flows
land in ``test_nodes_messages_db.py`` — deferred to batch pytest
per memory ``feedback_pause_before_pytest.md``.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from src.app.core.chatbots.channel_bridge import (
    _escape_for_channel,
    render_variables,
)
from src.app.core.chatbots.engine import NODE_REGISTRY
from src.app.core.chatbots.nodes import _shared

# --- Registry side-effect --------------------------------------------------


def test_all_step7_node_types_registered() -> None:
    """Package import in ``chatbots/__init__.py`` registers each
    handler. Guardrail against a future refactor that forgets one."""
    for t in (
        "text_button",
        "media_button",
        "list",
        "template",
        "catalog_message",
        "single_product",
        "multi_product",
    ):
        assert t in NODE_REGISTRY, f"node '{t}' not registered"


# --- Variable resolver ----------------------------------------------------


def test_render_variables_answers() -> None:
    text = "Hi {{answers.name}}, budget?"
    ctx = {"answers": {"name": "Alex"}, "channel": "whatsapp"}
    assert render_variables(text, run_context=ctx) == "Hi Alex, budget?"


def test_render_variables_contact_field() -> None:
    text = "Hi {{contact.first_name}}"
    ctx = {"answers": {}, "channel": "whatsapp"}
    assert render_variables(text, run_context=ctx, contact_data={"first_name": "Asha"}) == "Hi Asha"


def test_render_variables_run_scope() -> None:
    text = "Channel: {{run.channel}}"
    ctx = {"answers": {}, "channel": "email"}
    assert render_variables(text, run_context=ctx, channel="email") == "Channel: email"


def test_render_variables_missing_renders_empty() -> None:
    text = "Hi {{answers.missing}} bye"
    assert render_variables(text, run_context={"answers": {}}) == "Hi  bye"


def test_render_variables_escapes_html_for_email() -> None:
    """Case M4 — no XSS via customer text in email bodies."""
    text = "Reply from {{answers.name}}"
    ctx = {"answers": {"name": "<script>alert(1)</script>"}}
    rendered = render_variables(text, run_context=ctx, channel="email")
    assert "&lt;script&gt;" in rendered
    assert "<script>" not in rendered


def test_render_variables_strips_control_chars_for_wa() -> None:
    """Case M4 — control characters that would break WA's client UI
    are stripped from ``answers.*`` substitutions."""
    text = "Reply: {{answers.name}}"
    ctx = {"answers": {"name": "hi\x00\x01there"}}
    rendered = render_variables(text, run_context=ctx, channel="whatsapp")
    assert "\x00" not in rendered
    assert "\x01" not in rendered
    assert "hi" in rendered
    assert "there" in rendered


def test_escape_for_channel_preserves_wa_newlines() -> None:
    assert "\n" in _escape_for_channel("line1\nline2", channel="whatsapp")
    assert "\t" in _escape_for_channel("col1\tcol2", channel="whatsapp")


# --- Button-reply matcher -------------------------------------------------


def test_match_button_reply_exact_title() -> None:
    buttons = [{"id": "yes", "title": "Yes"}, {"id": "no", "title": "No"}]
    assert _shared.match_button_reply("yes", buttons) == "yes"
    assert _shared.match_button_reply("YES", buttons) == "yes"
    assert _shared.match_button_reply("No", buttons) == "no"


def test_match_button_reply_prefix() -> None:
    buttons = [{"id": "yes", "title": "Yes"}]
    assert _shared.match_button_reply("Yes I do", buttons) == "yes"


def test_match_button_reply_numbered() -> None:
    buttons = [
        {"id": "a", "title": "Alpha"},
        {"id": "b", "title": "Beta"},
        {"id": "c", "title": "Gamma"},
    ]
    assert _shared.match_button_reply("1", buttons) == "a"
    assert _shared.match_button_reply("2.", buttons) == "b"
    assert _shared.match_button_reply("Reply 3", buttons) == "c"


def test_match_button_reply_no_match_returns_none() -> None:
    buttons = [{"id": "yes", "title": "Yes"}]
    assert _shared.match_button_reply("maybe", buttons) is None
    assert _shared.match_button_reply("", buttons) is None
    assert _shared.match_button_reply("99", buttons) is None


# --- Resume-from-park flag helpers ---------------------------------------


def test_is_resumed_flag_reads_context() -> None:
    ctx = SimpleNamespace(run_context={"resumed_from_park": True})
    assert _shared.is_resumed_from_park(ctx) is True

    ctx2 = SimpleNamespace(run_context={"resumed_from_park": False})
    assert _shared.is_resumed_from_park(ctx2) is False

    ctx3 = SimpleNamespace(run_context={})
    assert _shared.is_resumed_from_park(ctx3) is False


def test_clear_resume_flag_returns_patch() -> None:
    assert _shared.clear_resume_flag() == {"resumed_from_park": False}


# --- Stub handlers --------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "node_type",
    ["catalog_message", "single_product", "multi_product"],
)
async def test_commerce_stubs_return_errored(node_type: str) -> None:
    """v1 stubs error cleanly so operators see the empty-state
    reason. Real handlers land with a future WA Commerce track."""
    handler = NODE_REGISTRY[node_type]
    fake_ctx = SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4()),
        bot=SimpleNamespace(id=uuid.uuid4()),
        node_id="n1",
        node_type=node_type,
        node_config={},
        run_context={},
        is_test=True,
    )
    result = await handler(fake_ctx)
    assert result.error is not None
    assert "Commerce" in result.error or "commerce" in result.error


# --- Config validation (handler-level) -----------------------------------


@pytest.mark.asyncio
async def test_text_button_rejects_missing_body() -> None:
    from src.app.core.chatbots.nodes.text_button import handle

    fake_ctx = SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4(), conversation_id=None, contact_id=None),
        bot=SimpleNamespace(id=uuid.uuid4()),
        node_id="n1",
        node_type="text_button",
        node_config={"buttons": [{"id": "a", "title": "A"}]},
        run_context={},
        is_test=True,
    )
    result = await handle(fake_ctx)
    assert result.error is not None
    assert "body" in result.error.lower()


@pytest.mark.asyncio
async def test_text_button_rejects_too_many_buttons() -> None:
    from src.app.core.chatbots.nodes.text_button import handle

    fake_ctx = SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4(), conversation_id=None, contact_id=None),
        bot=SimpleNamespace(id=uuid.uuid4()),
        node_id="n1",
        node_type="text_button",
        node_config={
            "body": "hi",
            "buttons": [{"id": f"b{i}", "title": f"B{i}"} for i in range(4)],
        },
        run_context={},
        is_test=True,
    )
    result = await handle(fake_ctx)
    assert result.error is not None
    assert "1-3" in result.error


@pytest.mark.asyncio
async def test_text_button_rejects_body_over_1024_chars() -> None:
    from src.app.core.chatbots.nodes.text_button import handle

    fake_ctx = SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4(), conversation_id=None, contact_id=None),
        bot=SimpleNamespace(id=uuid.uuid4()),
        node_id="n1",
        node_type="text_button",
        node_config={
            "body": "x" * 1025,
            "buttons": [{"id": "a", "title": "A"}],
        },
        run_context={},
        is_test=True,
    )
    result = await handle(fake_ctx)
    assert result.error is not None
    assert "1024" in result.error


@pytest.mark.asyncio
async def test_list_rejects_over_10_rows() -> None:
    from src.app.core.chatbots.nodes.list import handle

    sections = [
        {
            "title": "sec",
            "rows": [{"id": f"r{i}", "title": f"R{i}"} for i in range(11)],
        }
    ]
    fake_ctx = SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4(), conversation_id=None, contact_id=None),
        bot=SimpleNamespace(id=uuid.uuid4()),
        node_id="n1",
        node_type="list",
        node_config={"body": "pick", "sections": sections},
        run_context={},
        is_test=True,
    )
    result = await handle(fake_ctx)
    assert result.error is not None
    assert "10" in result.error


@pytest.mark.asyncio
async def test_template_rejects_missing_id() -> None:
    from src.app.core.chatbots.nodes.template import handle

    fake_ctx = SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4(), conversation_id=None, contact_id=None),
        bot=SimpleNamespace(id=uuid.uuid4()),
        node_id="n1",
        node_type="template",
        node_config={"variables": {}},
        run_context={},
        is_test=True,
    )
    result = await handle(fake_ctx)
    assert result.error is not None
    assert "template_id" in result.error


@pytest.mark.asyncio
async def test_template_rejects_bad_uuid() -> None:
    from src.app.core.chatbots.nodes.template import handle

    fake_ctx = SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4(), conversation_id=None, contact_id=None),
        bot=SimpleNamespace(id=uuid.uuid4()),
        node_id="n1",
        node_type="template",
        node_config={"template_id": "not-a-uuid", "variables": {}},
        run_context={},
        is_test=True,
    )
    result = await handle(fake_ctx)
    assert result.error is not None
    assert "UUID" in result.error


# --- Reply routing: No match + re-send -------------------------------------


def _reply_ctx(
    node_type: str,
    config: dict,
    *,
    reply: str,
    edges: list[dict] | None = None,
) -> SimpleNamespace:
    """A resumed (customer replied) run with no linked conversation."""
    return SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4(), conversation_id=None, contact_id=None),
        bot=SimpleNamespace(id=uuid.uuid4(), graph={"edges": edges or []}),
        node_id="n1",
        node_type=node_type,
        node_config=config,
        run_context={"resumed_from_park": True, "last_inbound_text": reply},
        is_test=True,
    )


_BUTTONS = {"body": "Pick", "buttons": [{"id": "yes", "title": "Yes"}, {"id": "no", "title": "No"}]}
_NO_MATCH_EDGE = {"id": "e1", "source": "n1", "target": "n2", "label": "no_match"}


@pytest.mark.asyncio
async def test_text_button_match_follows_button_port() -> None:
    from src.app.core.chatbots.nodes.text_button import handle

    result = await handle(_reply_ctx("text_button", _BUTTONS, reply="No"))
    assert result.next_edge_label == "no"
    assert result.context_patch == {"resumed_from_park": False}


@pytest.mark.asyncio
async def test_text_button_unmatched_reply_takes_wired_no_match_port() -> None:
    from src.app.core.chatbots.nodes.text_button import handle

    ctx = _reply_ctx("text_button", _BUTTONS, reply="hello", edges=[_NO_MATCH_EDGE])
    result = await handle(ctx)
    assert result.next_edge_label == "no_match"
    assert result.park_key is None


@pytest.mark.asyncio
async def test_text_button_unmatched_reply_without_port_resends_and_waits() -> None:
    """Never guesses a branch — shows the buttons again and re-parks."""
    from src.app.core.chatbots.nodes.text_button import handle

    result = await handle(_reply_ctx("text_button", _BUTTONS, reply="hello"))
    assert result.next_edge_label is None
    assert result.park_key == ("button_click", "test")
    assert result.output["send_kind"] == "interactive_buttons"
    assert result.output["matched"] is None
    assert result.context_patch == {"resumed_from_park": False}


@pytest.mark.asyncio
async def test_list_unmatched_reply_takes_wired_no_match_port() -> None:
    from src.app.core.chatbots.nodes.list import handle

    config = {
        "body": "Pick",
        "button_text": "Choose",
        "sections": [{"title": "S", "rows": [{"id": "a", "title": "Sales"}]}],
    }
    ctx = _reply_ctx("list", config, reply="pizza", edges=[_NO_MATCH_EDGE])
    result = await handle(ctx)
    assert result.next_edge_label == "no_match"


@pytest.mark.asyncio
async def test_list_unmatched_reply_without_port_resends_list() -> None:
    from src.app.core.chatbots.nodes.list import handle

    config = {
        "body": "Pick",
        "button_text": "Choose",
        "sections": [{"title": "S", "rows": [{"id": "a", "title": "Sales"}]}],
    }
    result = await handle(_reply_ctx("list", config, reply="pizza"))
    assert result.park_key == ("list_row_click", "test")
    assert result.output["send_kind"] == "interactive_list"


# --- Media Button ----------------------------------------------------------


@pytest.mark.asyncio
async def test_media_button_without_media_errors() -> None:
    from src.app.core.chatbots.nodes.media_button import handle

    ctx = _reply_ctx("media_button", {**_BUTTONS, "header_media": None}, reply="")
    ctx.run_context = {}
    result = await handle(ctx)
    assert result.error is not None
    assert "upload" in result.error


@pytest.mark.asyncio
async def test_media_button_sends_header_media_with_buttons() -> None:
    from src.app.core.chatbots.nodes.media_button import handle

    media = {
        "type": "image",
        "file_key": "org/chatbots/media/x.png",
        "filename": "x.png",
        "mime_type": "image/png",
    }
    ctx = _reply_ctx("media_button", {**_BUTTONS, "header_media": media}, reply="")
    ctx.run_context = {}
    result = await handle(ctx)
    assert result.park_key == ("button_click", "test")
    assert result.output["header_media"] == media
    assert result.output["buttons"] == _BUTTONS["buttons"]


@pytest.mark.asyncio
async def test_media_button_accepts_legacy_media_id() -> None:
    assert _shared.stored_media_error({"type": "video", "media_id": "123"}) is None
    assert _shared.stored_media_error({"type": "audio", "media_id": "123"}) is not None


# --- Template: failed port -------------------------------------------------


@pytest.mark.asyncio
async def test_template_send_failure_routes_to_failed_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.chatbots.nodes import template as template_node
    from src.app.core.conversations import service as conversations_service

    calls: dict = {}

    async def _conversation(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(id=uuid.uuid4())

    async def _reject(*_a: object, **kwargs: object) -> None:
        calls.update(kwargs)
        raise ValueError("template_not_approved")

    monkeypatch.setattr(_shared, "load_conversation", _conversation)
    monkeypatch.setattr(conversations_service, "send_template_message", _reject)
    ctx = _reply_ctx("template", {"template_id": str(uuid.uuid4()), "variables": {}}, reply="")
    ctx.run_context = {}
    ctx.is_test = False
    result = await template_node.handle(ctx)

    assert result.next_edge_label == "failed"
    assert result.error is not None and "template_not_approved" in result.error
    # Bot sends never pass a (fake) user — the chat must not be claimed.
    assert calls["user_id"] is None
    assert calls["chatbot_run_id"] == ctx.run.id


# --- Send Message ------------------------------------------------------------


def _send_ctx(config: dict) -> SimpleNamespace:
    return SimpleNamespace(
        session=None,
        run=SimpleNamespace(id=uuid.uuid4(), conversation_id=None, contact_id=None),
        bot=SimpleNamespace(id=uuid.uuid4(), graph={"edges": []}),
        node_id="n1",
        node_type="send_message",
        node_config=config,
        run_context={},
        is_test=True,
    )


_FILE = {
    "type": "document",
    "file_key": "org/chatbots/media/plan.pdf",
    "filename": "plan.pdf",
    "mime_type": "application/pdf",
}


@pytest.mark.asyncio
async def test_send_message_sends_and_moves_on_without_waiting() -> None:
    from src.app.core.chatbots.nodes.send_message import handle

    result = await handle(_send_ctx({"body": "Here's the plan", "media": _FILE}))
    assert result.error is None
    assert result.park_key is None  # never waits for a reply
    assert result.next_edge_label is None  # default "Next" edge
    assert result.output["text"] == "Here's the plan"
    assert result.output["media"] == _FILE


@pytest.mark.asyncio
async def test_send_message_file_only_is_allowed() -> None:
    from src.app.core.chatbots.nodes.send_message import handle

    result = await handle(_send_ctx({"body": "", "media": _FILE}))
    assert result.error is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("config", "reason"),
    [
        ({"body": "  ", "media": None}, "message, a file, or both"),
        ({"body": "x" * 4097}, "4096"),
        ({"body": "x" * 1025, "media": _FILE}, "1024"),
        ({"body": "hi", "media": {"type": "image"}}, "uploaded"),
    ],
)
async def test_send_message_rejects_bad_config(config: dict, reason: str) -> None:
    from src.app.core.chatbots.nodes.send_message import handle

    result = await handle(_send_ctx(config))
    assert result.error is not None
    assert reason in result.error
