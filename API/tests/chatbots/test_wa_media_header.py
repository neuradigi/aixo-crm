"""WhatsApp Media Button — header envelope + media id cache (pure, no network)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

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


# --- Media id cache ---------------------------------------------------------


@pytest.fixture
def meta_uploads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stub storage + Meta upload; each upload returns a new id."""
    from src.app.core.chatbots import channel_bridge
    from src.app.core.conversations import media_upload
    from src.app.shared import storage

    uploads: list[str] = []

    async def _upload(**_kwargs: object) -> str:
        uploads.append(f"m{len(uploads) + 1}")
        return uploads[-1]

    class _Storage:
        async def get(self, _key: str) -> bytes:
            return b"img"

    monkeypatch.setattr(media_upload, "upload_to_meta", _upload)
    monkeypatch.setattr(storage, "get_storage", lambda: _Storage())
    monkeypatch.setattr(channel_bridge, "_wa_media_ids", {})
    return uploads


def _media_interactive(org_id: uuid.UUID) -> dict:
    return {
        "kind": "reply_buttons",
        "body": "Look",
        "buttons": [{"id": "yes", "title": "Yes"}],
        "header": {
            "media": {
                "type": "image",
                "file_key": f"{org_id}/chatbots/media/a.png",
                "filename": "a.png",
                "mime_type": "image/png",
            }
        },
    }


_ADAPTER = SimpleNamespace(_phone_id="p1", _token="t", _api_version="v19.0")


@pytest.mark.asyncio
async def test_media_id_uploaded_once_then_reused(meta_uploads: list[str]) -> None:
    from src.app.core.chatbots.channel_bridge import _with_meta_media

    org_id = uuid.uuid4()
    first, _, first_cached = await _with_meta_media(
        _ADAPTER, org_id=org_id, interactive=_media_interactive(org_id), attachments=[]
    )
    second, _, second_cached = await _with_meta_media(
        _ADAPTER, org_id=org_id, interactive=_media_interactive(org_id), attachments=[]
    )
    assert meta_uploads == ["m1"]
    assert (first_cached, second_cached) == (False, True)
    assert first["header"]["media"]["id"] == second["header"]["media"]["id"] == "m1"


@pytest.mark.asyncio
async def test_rejected_cached_media_id_is_reuploaded_and_resent(
    meta_uploads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.app.core.chatbots import channel_bridge
    from src.app.core.conversations.adapters import whatsapp
    from src.app.core.conversations.models import ConversationChannel

    org_id = uuid.uuid4()
    sent_ids: list[str] = []

    class _Adapter:
        _phone_id, _token, _api_version = "p1", "t", "v19.0"

        async def send(self, **kwargs: object) -> str:
            media_id = kwargs["interactive"]["header"]["media"]["id"]  # type: ignore[index]
            sent_ids.append(media_id)
            if media_id == "m1":
                raise whatsapp.WhatsAppSendError("media id expired")
            return "ok"

    async def _resolve(*_a: object, **_k: object) -> _Adapter:
        return _Adapter()

    monkeypatch.setattr(whatsapp, "resolve_whatsapp_adapter", _resolve)
    # Seed the cache with an id Meta will reject.
    channel_bridge._wa_media_ids[("p1", f"{org_id}/chatbots/media/a.png")] = (
        "m1",
        datetime.now(UTC) + timedelta(days=1),
    )
    meta_uploads.append("m1")
    conversation = SimpleNamespace(
        org_id=org_id, external_id="919000000001", channel=ConversationChannel.whatsapp
    )
    result, _ = await channel_bridge._dispatch_channel_send(
        None,  # type: ignore[arg-type]
        conversation=conversation,
        text="Look",
        interactive=_media_interactive(org_id),
        attachments=[],
    )
    assert result == "ok"
    assert sent_ids == ["m1", "m2"]


@pytest.mark.asyncio
async def test_file_attachment_swapped_for_meta_media_id(meta_uploads: list[str]) -> None:
    """Send Message files go out as a media message; the outbound row
    keeps the Meta id the inbox media proxy reads, not the storage key."""
    from src.app.core.chatbots.channel_bridge import _with_meta_media

    org_id = uuid.uuid4()
    attachment = {
        "type": "document",
        "file_key": f"{org_id}/chatbots/media/plan.pdf",
        "filename": "plan.pdf",
        "mime_type": "application/pdf",
        "caption": "Floor plan",
    }
    _, sent, cached = await _with_meta_media(
        _ADAPTER, org_id=org_id, interactive=None, attachments=[attachment]
    )
    assert sent == [
        {
            "type": "document",
            "filename": "plan.pdf",
            "mime_type": "application/pdf",
            "caption": "Floor plan",
            "media_id": "m1",
        }
    ]
    assert cached is False
