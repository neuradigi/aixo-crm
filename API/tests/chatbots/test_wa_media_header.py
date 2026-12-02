"""WhatsApp interactive envelope — Media Button header (pure, no network)."""

from __future__ import annotations

from src.app.core.conversations.adapters.whatsapp import _build_interactive_envelope


def _buttons(header: dict | None) -> dict:
    interactive = {
        "kind": "reply_buttons",
        "body": "Take a look",
        "buttons": [{"id": "yes", "title": "Yes"}],
    }
    if header is not None:
        interactive["header"] = header
    return _build_interactive_envelope(to="919000000001", interactive=interactive)


def test_image_header_sent_in_same_message_as_buttons() -> None:
    block = _buttons({"media": {"type": "image", "id": "m1"}})["interactive"]
    assert block["header"] == {"type": "image", "image": {"id": "m1"}}
    assert block["type"] == "button"


def test_document_header_carries_filename() -> None:
    block = _buttons({"media": {"type": "document", "id": "m2", "filename": "plan.pdf"}})[
        "interactive"
    ]
    assert block["header"] == {"type": "document", "document": {"id": "m2", "filename": "plan.pdf"}}


def test_text_header_still_supported() -> None:
    block = _buttons({"text": "Welcome"})["interactive"]
    assert block["header"] == {"type": "text", "text": "Welcome"}
