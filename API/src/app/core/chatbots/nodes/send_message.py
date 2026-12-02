"""Send Message node — a plain bot message that doesn't wait.

Sends text, an uploaded file (image / video / document) captioned with
the text, or both — then the run moves straight on through the default
edge. The step to use for "Thanks! Here's our brochure." mid-flow,
where Ask Question would wait for a reply and End Bot would stop.

Config shape::

    {
      "body": "Here's the floor plan:",
      "media": {
        "type": "document",
        "file_key": "<org_id>/chatbots/media/<uuid>.pdf",
        "filename": "floor-plan.pdf",
        "mime_type": "application/pdf"
      }
    }

Output ports: the default (unlabelled) edge = sent; ``session_expired``
when the WhatsApp 24h window is closed (route it to a Template step).
"""

from __future__ import annotations

from src.app.core.chatbots import channel_bridge
from src.app.core.chatbots.engine import (
    NodeExecutionContext,
    NodeResult,
    register_node,
)
from src.app.core.chatbots.nodes import _shared

_NODE_TYPE = "send_message"
# WhatsApp limits: a text message, or a caption on a file.
_TEXT_MAX = 4096
_CAPTION_MAX = 1024


async def handle(ctx: NodeExecutionContext) -> NodeResult:
    cfg = ctx.node_config or {}
    body_raw = str(cfg.get("body") or "")
    media = cfg.get("media") or None

    if media is not None:
        error = _shared.stored_media_error(media)
        if error is not None:
            return _shared.errored_result(f"send_message {error}")
    if not body_raw.strip() and media is None:
        return _shared.errored_result("send_message needs a message, a file, or both")
    limit = _CAPTION_MAX if media is not None else _TEXT_MAX
    if len(body_raw) > limit:
        return _shared.errored_result(f"send_message.body exceeds {limit} chars (WA API limit)")

    conversation = await _shared.load_conversation(
        ctx.session, conversation_id=ctx.run.conversation_id
    )
    contact_data = await _shared.load_contact_data(ctx.session, contact_id=ctx.run.contact_id)
    channel = _shared.channel_of(ctx)
    body = channel_bridge.render_variables(
        body_raw, run_context=ctx.run_context, contact_data=contact_data, channel=channel
    )

    if not await _shared.wa_window_open_or_take_session_expired(
        ctx.session, conversation=conversation
    ):
        return NodeResult(
            next_edge_label="session_expired",
            skip_reason="wa_session_window_closed",
            output={"channel": channel},
        )

    if conversation is None:
        transcript = {"send_kind": "message", "text": body, "test_mode": True}
        if media is not None:
            transcript["media"] = media
    else:
        transcript = await channel_bridge.send_bot_message(
            ctx.session,
            conversation=conversation,
            run_id=ctx.run.id,
            text=body,
            media=media,
            is_test=ctx.is_test,
        )
    return NodeResult(output=transcript)


register_node(_NODE_TYPE, handle)
