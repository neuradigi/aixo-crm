"""Media Button node (``tasks/chatbot-builder`` Step 7).

Same shape as :mod:`text_button` plus a media header (image / video /
document) sent in the SAME WhatsApp interactive message. The operator
uploads the file through ``POST /chatbots/media``; the config keeps the
storage key and :mod:`channel_bridge` registers the file with Meta at
send time, so the bot never depends on a Meta ``media_id`` that expires
30 days after upload. No URL fetch (Decision §16 / Case H5 —
SSRF-safe).

Config shape::

    {
      "body": "Check this out!",
      "header_media": {
        "type": "image",
        "file_key": "<org_id>/chatbots/media/<uuid>.png",
        "filename": "brochure.png",
        "mime_type": "image/png"
      },
      "buttons": [...]
    }

Bots saved before the upload flow carry ``{"type", "media_id"}``
instead of ``file_key`` — that id is still sent as-is.
"""

from __future__ import annotations

from typing import Any

from src.app.core.chatbots.engine import (
    NodeExecutionContext,
    NodeResult,
    register_node,
)
from src.app.core.chatbots.nodes import _shared, text_button

_NODE_TYPE = "media_button"
_ALLOWED_MEDIA_TYPES = frozenset({"image", "video", "document"})


def header_media_error(header_media: Any) -> str | None:
    """Why ``header_media`` can't be sent, or ``None`` when it can."""
    if not isinstance(header_media, dict):
        return "media_button needs an uploaded image, video or document"
    if header_media.get("type") not in _ALLOWED_MEDIA_TYPES:
        return f"header_media.type must be one of {sorted(_ALLOWED_MEDIA_TYPES)}"
    if not header_media.get("file_key") and not header_media.get("media_id"):
        return "media_button needs an uploaded image, video or document"
    return None


async def handle(ctx: NodeExecutionContext) -> NodeResult:
    header_media = (ctx.node_config or {}).get("header_media")
    error = header_media_error(header_media)
    if error is not None:
        return _shared.errored_result(error)
    if _shared.is_resumed_from_park(ctx):
        return await text_button.resolve_button_reply(ctx, header_media=header_media)
    return await text_button.send_and_park(ctx, header_media=header_media)


register_node(_NODE_TYPE, handle)
