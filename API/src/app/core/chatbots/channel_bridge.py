"""Channel-agnostic helpers shared by the chatbot runtime.

Step 6 lands only the WhatsApp 24h session-window check. Steps 7-10
extend this module with the actual interactive-send methods
(``send_text_button``, ``send_list``, ``send_template``, …) and the
per-channel escaping used by the answer-variable resolver.

The 24h helper reads :attr:`Conversation.last_customer_message_at`
(populated by ``conversations/service.py:receive_webhook``). NULL
means the customer has never sent — treat as OUTSIDE the window so
a fresh bot flow requires a template first send.

Every send helper serves WhatsApp and email: WhatsApp goes through
the channel adapter, email through ``send_email`` (threaded reply,
choices as signed reply links — :func:`send_bot_email`).
"""

from __future__ import annotations

import html as _html
import logging
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.chatbots.email_render import EmailChoice, render_bot_email
from src.app.core.conversations.models import (
    Conversation,
    ConversationChannel,
)
from src.app.core.conversations.utils import OutboundAttachment

# WhatsApp's customer-service window is 24 hours after the customer's
# last inbound. Free-form outbound outside that window is a Meta policy
# violation → account penalties. All send-capable WA node handlers
# check this before dispatch (Step 7 onwards).
_WA_SESSION_WINDOW = timedelta(hours=24)


async def is_within_wa_window(
    session: AsyncSession,
    *,
    conversation: Conversation,
    now: datetime | None = None,
) -> bool:
    """True iff the WhatsApp 24h customer-service window is open on
    the given conversation. Non-WA conversations always return True —
    the check is a no-op for email + other channels."""
    if conversation.channel != ConversationChannel.whatsapp:
        return True

    last = conversation.last_customer_message_at
    if last is None:
        return False

    reference = now or datetime.now(UTC)
    return (reference - last) < _WA_SESSION_WINDOW


async def is_within_wa_window_by_conv_id(
    session: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    now: datetime | None = None,
) -> bool:
    """Convenience wrapper that loads the conversation row itself.
    Prefer :func:`is_within_wa_window` when the caller already holds
    the loaded object."""
    from sqlalchemy import select

    conv = (
        await session.execute(select(Conversation).where(Conversation.id == conversation_id))
    ).scalar_one_or_none()
    if conv is None:
        return False
    return await is_within_wa_window(session, conversation=conv, now=now)


# --- Variable rendering ---------------------------------------------------
#
# Handlers resolve ``{{answers.<node_id>}}``, ``{{contact.<field>}}``,
# and ``{{run.<key>}}`` via :func:`render_variables` before sending.
# Missing variables render as empty strings — matches the templates
# variable engine's fallback (Case #24).

logger = logging.getLogger(__name__)

_VARIABLE_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


def render_variables(
    text: str,
    *,
    run_context: dict[str, Any],
    contact_data: dict[str, Any] | None = None,
    channel: str = "whatsapp",
) -> str:
    """Resolve ``{{answers.<id>}}`` / ``{{contact.<field>}}`` /
    ``{{run.<key>}}`` in a message body.

    Per-channel escaping applies at the render boundary (Case M4 —
    no XSS via customer text). WhatsApp payloads travel as JSON and
    httpx handles string-escape at serialize time, so WA rendering
    only strips control characters that would break the client UI.
    Email HTML bodies get :func:`html.escape` on every substituted
    value.
    """
    if not text or "{{" not in text:
        return text or ""

    answers = run_context.get("answers") or {}
    run_scope = {
        "conversation_id": run_context.get("conversation_id"),
        "contact_id": run_context.get("contact_id"),
        "last_inbound_text": run_context.get("last_inbound_text") or "",
        "channel": run_context.get("channel") or "",
    }
    contact_scope = contact_data or {}

    def _lookup(key: str) -> str:
        parts = key.split(".")
        if not parts:
            return ""
        head, rest = parts[0], parts[1:]
        if head == "answers":
            if not rest:
                return ""
            value = answers.get(rest[0], "")
            return str(value or "")
        if head == "contact":
            if not rest:
                return ""
            # ``contact.custom.<key>`` reads from the JSONB ``custom_data``
            # dict populated by :func:`_shared.load_contact_data`. Unknown
            # keys render as empty strings so a bot that references a
            # custom field the org later removes doesn't crash the send.
            if rest[0] == "custom":
                if len(rest) < 2:
                    return ""
                custom = contact_scope.get("custom_data") or {}
                value = custom.get(rest[1], "") if isinstance(custom, dict) else ""
                return str(value or "")
            value = contact_scope.get(rest[0], "")
            return str(value or "")
        if head == "lead":
            # ``lead.<field>`` + ``lead.custom.<key>`` read from the
            # ``_lead`` slot on the contact scope — the most recent
            # active lead for this contact, populated by
            # :func:`_shared.load_lead_data`. Empty when the contact
            # has no lead at all.
            lead_scope = contact_scope.get("_lead") or {}
            if not isinstance(lead_scope, dict) or not rest:
                return ""
            if rest[0] == "custom":
                if len(rest) < 2:
                    return ""
                custom = lead_scope.get("custom_data") or {}
                value = custom.get(rest[1], "") if isinstance(custom, dict) else ""
                return str(value or "")
            value = lead_scope.get(rest[0], "")
            return str(value or "")
        if head == "run":
            if not rest:
                return ""
            value = run_scope.get(rest[0], "")
            return str(value or "")
        return ""

    def _replace(match: re.Match[str]) -> str:
        raw = _lookup(match.group(1))
        return _escape_for_channel(raw, channel=channel)

    return _VARIABLE_RE.sub(_replace, text)


def _escape_for_channel(value: str, *, channel: str) -> str:
    """Per-channel safety escape. Values coming from
    ``answers.*`` originate as raw customer text — always sanitize
    before rendering into an outbound payload."""
    if channel == "email":
        return _html.escape(value, quote=True)
    # WhatsApp: strip control characters that would break the client
    # UI. JSON string-escape is handled by httpx at serialize time.
    return "".join(ch for ch in value if ch == "\n" or ch == "\t" or ord(ch) >= 0x20)


# --- Outbound send helpers ------------------------------------------------
#
# Bot outbounds bypass ``conversations/service.py:send_outbound``
# (which is the human-authored path with ``chatbot_run_id IS NULL``
# semantics — driving the Step-6 human-takeover hook). Bot outbounds
# always set ``chatbot_run_id`` and ``sender_user_id=NULL``.
#
# Email conversations go through ``send_email`` instead of a channel
# adapter (see :func:`send_bot_email`): buttons / list rows become
# signed reply links and a Media Button file rides as an attachment.


async def send_bot_text(
    session: AsyncSession,
    *,
    conversation: Conversation,
    run_id: uuid.UUID,
    text: str,
    is_test: bool = False,
) -> dict[str, Any]:
    """Send a plain-text message from a bot run. Returns a small
    dict for the step-run's ``output`` (transcript entry) — includes
    the persisted message id on real sends, ``None`` on test mode."""
    if is_test:
        return {"send_kind": "text", "text": text, "test_mode": True}

    if conversation.channel == ConversationChannel.email:
        msg_id = await send_bot_email(session, conversation=conversation, body=text, run_id=run_id)
        return {"send_kind": "text", "text": text, "message_id": str(msg_id)}

    ref, _ = await _dispatch_channel_send(
        session,
        conversation=conversation,
        text=text,
        interactive=None,
        attachments=[],
    )
    msg_id = await _persist_bot_outbound(
        session,
        conversation=conversation,
        run_id=run_id,
        text=text,
        interactive_payload=None,
        channel_message_id=ref.channel_message_id,
    )
    return {"send_kind": "text", "text": text, "message_id": str(msg_id)}


async def send_bot_interactive_buttons(
    session: AsyncSession,
    *,
    conversation: Conversation,
    run_id: uuid.UUID,
    node_id: str,
    body_text: str,
    buttons: list[dict[str, str]],
    header_text: str | None = None,
    header_media: dict[str, Any] | None = None,
    footer_text: str | None = None,
    is_test: bool = False,
) -> dict[str, Any]:
    """Send WhatsApp reply-buttons (max 3), optionally under a media
    header (``{type, file_key | media_id, filename, mime_type}``) —
    Meta allows a header of text OR media, so media wins when set.
    On email the buttons become reply links and the media file is
    attached."""
    interactive_payload: dict[str, Any] = {
        "kind": "reply_buttons",
        "body": body_text,
        "buttons": [{"id": b["id"], "title": b["title"]} for b in buttons],
    }
    if header_media:
        interactive_payload["header"] = {"media": dict(header_media)}
    elif header_text:
        interactive_payload["header"] = {"text": header_text}
    if footer_text:
        interactive_payload["footer"] = footer_text

    if is_test:
        transcript: dict[str, Any] = {
            "send_kind": "interactive_buttons",
            "body": body_text,
            "buttons": buttons,
            "test_mode": True,
        }
        if header_media:
            transcript["header_media"] = header_media
        return transcript

    if conversation.channel == ConversationChannel.email:
        choices = [
            EmailChoice(
                label=b["title"],
                url=await _reply_link(
                    session,
                    conversation=conversation,
                    run_id=run_id,
                    node_id=node_id,
                    choice_id=b["id"],
                    label=b["title"],
                ),
            )
            for b in buttons
        ]
        msg_id = await send_bot_email(
            session,
            conversation=conversation,
            body=body_text,
            choices=choices,
            attachments=await _email_attachments(conversation.org_id, header_media),
            run_id=run_id,
        )
    else:
        ref, _ = await _dispatch_channel_send(
            session,
            conversation=conversation,
            text=body_text,
            interactive=interactive_payload,
            attachments=[],
        )
        msg_id = await _persist_bot_outbound(
            session,
            conversation=conversation,
            run_id=run_id,
            text=body_text,
            interactive_payload=interactive_payload,
            channel_message_id=ref.channel_message_id,
        )
    sent: dict[str, Any] = {
        "send_kind": "interactive_buttons",
        "body": body_text,
        "buttons": buttons,
        "message_id": str(msg_id),
    }
    if header_media:
        sent["header_media"] = header_media
    return sent


async def send_bot_interactive_list(
    session: AsyncSession,
    *,
    conversation: Conversation,
    run_id: uuid.UUID,
    node_id: str,
    body_text: str,
    button_text: str,
    sections: list[dict[str, Any]],
    header_text: str | None = None,
    footer_text: str | None = None,
    is_test: bool = False,
) -> dict[str, Any]:
    """Send WhatsApp list message (up to 10 rows). On email every row
    becomes a reply link, grouped under its section title when the
    list has more than one section."""
    interactive_payload = {
        "kind": "list",
        "body": body_text,
        "button_text": button_text,
        "sections": sections,
    }
    if header_text:
        interactive_payload["header"] = {"text": header_text}
    if footer_text:
        interactive_payload["footer"] = footer_text

    if is_test:
        return {
            "send_kind": "interactive_list",
            "body": body_text,
            "sections": sections,
            "test_mode": True,
        }

    if conversation.channel == ConversationChannel.email:
        grouped = len(sections) > 1
        choices = [
            EmailChoice(
                label=row["title"],
                url=await _reply_link(
                    session,
                    conversation=conversation,
                    run_id=run_id,
                    node_id=node_id,
                    choice_id=row["id"],
                    label=row["title"],
                ),
                description=row.get("description") or None,
                section=(section.get("title") or None) if grouped else None,
            )
            for section in sections
            for row in section["rows"]
        ]
        msg_id = await send_bot_email(
            session, conversation=conversation, body=body_text, choices=choices, run_id=run_id
        )
    else:
        ref, _ = await _dispatch_channel_send(
            session,
            conversation=conversation,
            text=body_text,
            interactive=interactive_payload,
            attachments=[],
        )
        msg_id = await _persist_bot_outbound(
            session,
            conversation=conversation,
            run_id=run_id,
            text=body_text,
            interactive_payload=interactive_payload,
            channel_message_id=ref.channel_message_id,
        )
    return {
        "send_kind": "interactive_list",
        "body": body_text,
        "sections": sections,
        "message_id": str(msg_id),
    }


async def send_bot_message(
    session: AsyncSession,
    *,
    conversation: Conversation,
    run_id: uuid.UUID,
    text: str,
    media: dict[str, Any] | None = None,
    is_test: bool = False,
) -> dict[str, Any]:
    """A plain bot message (Send Message step): text, an uploaded file
    (``{type, file_key | media_id, filename, mime_type}``) captioned
    with the text, or both. No reply is awaited. On email the file is
    attached."""
    transcript: dict[str, Any] = {"send_kind": "message", "text": text}
    if media:
        transcript["media"] = media
    if is_test:
        return {**transcript, "test_mode": True}

    if conversation.channel == ConversationChannel.email:
        msg_id = await send_bot_email(
            session,
            conversation=conversation,
            body=text,
            attachments=await _email_attachments(conversation.org_id, media),
            run_id=run_id,
        )
        return {**transcript, "message_id": str(msg_id)}

    attachments = [{**media, "caption": text or None}] if media else []
    ref, sent_attachments = await _dispatch_channel_send(
        session,
        conversation=conversation,
        text=text,
        interactive=None,
        attachments=attachments,
    )
    # The inbox row needs text; a file-only message reads "[image]".
    row_text = text if text or not media else f"[{media['type']}]"
    msg_id = await _persist_bot_outbound(
        session,
        conversation=conversation,
        run_id=run_id,
        text=row_text,
        interactive_payload=None,
        channel_message_id=ref.channel_message_id,
        attachments=sent_attachments,
    )
    return {**transcript, "message_id": str(msg_id)}


async def send_bot_email(
    session: AsyncSession,
    *,
    conversation: Conversation,
    body: str,
    choices: Sequence[EmailChoice] = (),
    attachments: Sequence[OutboundAttachment] = (),
    run_id: uuid.UUID | None = None,
    ai_assistant_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Reply on an email conversation through ``send_email``: threaded
    on the latest email in the conversation with a ``Re:`` subject,
    from the org's default sender (the same cascade every other send
    uses). Authored by the bot run, or by the AI assistant an Assign-AI
    step handed the chat to. Returns the persisted Message id."""
    from src.app.core.ai_assistants.email_threading import reply_subject
    from src.app.core.conversations import data_access as conversations_dal
    from src.app.core.conversations.adapters.email import send_email

    if conversation.contact_id is None:
        raise ValueError("email conversation has no linked contact to reply to")

    anchor = await conversations_dal.get_last_threadable_message(session, conversation.id)
    inbound_subject = (anchor.payload or {}).get("subject") if anchor is not None else None
    rendered = render_bot_email(body, choices)
    result = await send_email(
        session,
        org_id=conversation.org_id,
        chatbot_run_id=None if ai_assistant_id is not None else run_id,
        ai_assistant_id=ai_assistant_id,
        contact_id=conversation.contact_id,
        subject=reply_subject(inbound_subject),
        body_text=rendered.text,
        body_html=rendered.html,
        in_reply_to_message_id=anchor.id if anchor is not None else None,
        conversation_id=conversation.id,
        attachments=attachments,
    )
    return result.message.id


# --- Internals ------------------------------------------------------------


async def _reply_link(
    session: AsyncSession,
    *,
    conversation: Conversation,
    run_id: uuid.UUID,
    node_id: str,
    choice_id: str,
    label: str,
) -> str:
    """Absolute signed reply URL for one email choice. Clicking it lands
    on the prefetch-safe confirm page; confirming records ``label`` as
    the customer's reply and resumes the parked run."""
    from config import API_BASE_URL
    from src.app.core.chatbots import signed_reply_urls

    signed = await signed_reply_urls.generate(
        session,
        org_id=conversation.org_id,
        run_id=run_id,
        node_id=node_id,
        button_id=choice_id,
        button_label=label,
        contact_id=conversation.contact_id,
        channel="email",
    )
    return f"{API_BASE_URL.rstrip('/')}{signed.url}"


async def _email_attachments(
    org_id: uuid.UUID, header_media: dict[str, Any] | None
) -> list[OutboundAttachment]:
    """A Media Button's uploaded file as an email attachment. A legacy
    pasted WhatsApp media id has no file to attach — the email goes
    out with the text and links only."""
    if not header_media or not header_media.get("file_key"):
        return []
    from src.app.core.conversations.utils import prepare_email_attachments
    from src.app.shared.storage import get_storage
    from src.app.shared.storage.keys import assert_org_key

    key = assert_org_key(org_id, str(header_media["file_key"]))
    data = await get_storage().get(key)
    return prepare_email_attachments(
        [(header_media.get("filename"), header_media.get("mime_type"), data)]
    )


async def _dispatch_channel_send(
    session: AsyncSession,
    *,
    conversation: Conversation,
    text: str,
    interactive: dict[str, Any] | None,
    attachments: list[dict[str, Any]],
) -> tuple[Any, list[dict[str, Any]]]:
    """Resolve the right adapter for the conversation's channel and
    dispatch the send. Bot-outbound path — bypasses the block-list
    pre-flight in ``send_outbound`` because bot flows on blocked
    numbers can't happen (contact opt-out is checked upstream in
    the trigger matcher). Returns the adapter's send ref and the
    attachments as sent (stored files swapped for Meta media ids) for
    the outbound Message row."""
    from src.app.core.conversations.adapters.whatsapp import (
        WhatsAppSendError,
        resolve_whatsapp_adapter,
    )
    from src.app.core.conversations.registry import resolve

    def _kwargs(
        send_interactive: dict[str, Any] | None, send_attachments: list[dict[str, Any]]
    ) -> dict[str, Any]:
        send_kwargs: dict[str, Any] = {
            "org_id": conversation.org_id,
            "external_id": conversation.external_id,
            "text": text,
            "attachments": send_attachments,
        }
        if send_interactive is not None:
            send_kwargs["interactive"] = send_interactive
        return send_kwargs

    if conversation.channel != ConversationChannel.whatsapp:
        ref = await resolve(conversation.channel).send(**_kwargs(interactive, attachments))
        return ref, attachments

    adapter = await resolve_whatsapp_adapter(
        session,
        phone_id=getattr(conversation, "received_via_phone_id", None),
    )
    send_interactive, send_attachments, cached = await _with_meta_media(
        adapter, org_id=conversation.org_id, interactive=interactive, attachments=attachments
    )
    try:
        ref = await adapter.send(**_kwargs(send_interactive, send_attachments))
    except WhatsAppSendError:
        if not cached:
            raise
        # Meta no longer accepts a cached media id (deleted / number
        # re-registered) — upload the file afresh and send once more.
        send_interactive, send_attachments, _ = await _with_meta_media(
            adapter,
            org_id=conversation.org_id,
            interactive=interactive,
            attachments=attachments,
            refresh=True,
        )
        ref = await adapter.send(**_kwargs(send_interactive, send_attachments))
    return ref, send_attachments


# Meta media ids expire 30 days after upload. One is reused for 25 days
# per (sending number, stored file), so repeat sends of the same Media
# Button skip the re-upload. Per-process and best-effort: a restart or
# another worker just uploads once more. A replaced file gets a new
# storage key, so it never reuses the old id.
_WA_MEDIA_ID_TTL = timedelta(days=25)
_wa_media_ids: dict[tuple[str, str], tuple[str, datetime]] = {}


def _cached_wa_media_id(phone_id: str, file_key: str) -> str | None:
    hit = _wa_media_ids.get((phone_id, file_key))
    if hit is None or hit[1] <= datetime.now(UTC):
        return None
    return hit[0]


def _remember_wa_media_id(phone_id: str, file_key: str, media_id: str) -> None:
    now = datetime.now(UTC)
    for cache_key in [k for k, (_, expires) in _wa_media_ids.items() if expires <= now]:
        del _wa_media_ids[cache_key]
    _wa_media_ids[(phone_id, file_key)] = (media_id, now + _WA_MEDIA_ID_TTL)


async def _meta_media_id(
    adapter: Any,
    *,
    org_id: uuid.UUID,
    media: dict[str, Any],
    refresh: bool,
) -> tuple[str, bool]:
    """Meta media id for a stored file descriptor, and whether it came
    from the cache. An uploaded file (``file_key``) is registered via
    ``POST /{phone_id}/media`` and the id reused for 25 days
    (``refresh`` forces a new upload); a legacy pasted ``media_id`` is
    passed through untouched."""
    if media.get("media_id"):
        return str(media["media_id"]), False

    from src.app.core.conversations.media_upload import upload_to_meta
    from src.app.shared.storage import get_storage
    from src.app.shared.storage.keys import assert_org_key

    key = assert_org_key(org_id, str(media.get("file_key") or ""))
    cached_id = None if refresh else _cached_wa_media_id(adapter._phone_id, key)
    if cached_id is not None:
        return cached_id, True
    media_id = await upload_to_meta(
        phone_id=adapter._phone_id,
        token=adapter._token,
        api_version=adapter._api_version,
        file_bytes=await get_storage().get(key),
        mime_type=str(media.get("mime_type") or ""),
        filename=str(media.get("filename") or "file"),
    )
    _remember_wa_media_id(adapter._phone_id, key, media_id)
    return media_id, False


async def _with_meta_media(
    adapter: Any,
    *,
    org_id: uuid.UUID,
    interactive: dict[str, Any] | None,
    attachments: list[dict[str, Any]],
    refresh: bool = False,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], bool]:
    """Swap stored files for ones Meta can send — a Media Button header
    inside ``interactive`` and any ``file_key`` attachment (Send
    Message). Returns both, plus whether any id came from the cache so
    the caller can retry with a fresh upload."""
    cached = False
    header = (interactive or {}).get("header")
    media = header.get("media") if isinstance(header, dict) else None
    if interactive is not None and isinstance(media, dict):
        media_id, hit = await _meta_media_id(adapter, org_id=org_id, media=media, refresh=refresh)
        cached = cached or hit
        interactive = {
            **interactive,
            "header": {
                "media": {
                    "type": media.get("type"),
                    "id": media_id,
                    "filename": media.get("filename"),
                }
            },
        }

    sent_attachments: list[dict[str, Any]] = []
    for att in attachments:
        if isinstance(att, dict) and att.get("file_key"):
            media_id, hit = await _meta_media_id(adapter, org_id=org_id, media=att, refresh=refresh)
            cached = cached or hit
            att = {**{k: v for k, v in att.items() if k != "file_key"}, "media_id": media_id}
        sent_attachments.append(att)
    return interactive, sent_attachments, cached


async def _persist_bot_outbound(
    session: AsyncSession,
    *,
    conversation: Conversation,
    run_id: uuid.UUID,
    text: str,
    interactive_payload: dict[str, Any] | None,
    channel_message_id: str | None,
    attachments: list[dict[str, Any]] | None = None,
) -> uuid.UUID:
    """Insert the outbound Message row tagged with ``chatbot_run_id``.
    Layered-architecture exception: this helper stages the row via
    ``session.add``; it lives in ``channel_bridge`` (a helper module,
    same shape as ``core/integrations/whatsapp/auto_reply.py``)
    rather than :mod:`chatbots.data_access` because it composes an
    ORM object across two modules and commits its own transaction."""
    from datetime import UTC, datetime

    from src.app.core.conversations.models import Message, MessageDirection

    msg = Message(
        org_id=conversation.org_id,
        conversation_id=conversation.id,
        direction=MessageDirection.out,
        sender_user_id=None,
        text=text,
        attachments=attachments or [],
        interactive_payload=interactive_payload,
        channel_message_id=channel_message_id,
        payload={"authored_by": "chatbot"},
        chatbot_run_id=run_id,
        sent_at=datetime.now(UTC),
    )
    session.add(msg)
    conversation.last_message_at = msg.sent_at
    await session.commit()
    await session.refresh(msg)
    return msg.id


__all__: list[str] = [
    "is_within_wa_window",
    "is_within_wa_window_by_conv_id",
    "render_variables",
    "send_bot_email",
    "send_bot_message",
    "send_bot_text",
    "send_bot_interactive_buttons",
    "send_bot_interactive_list",
]
