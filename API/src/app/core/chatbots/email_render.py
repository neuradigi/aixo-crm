"""Email rendering for bot messages (pure — no DB, no I/O).

Bot steps write one message shape for every channel: a body plus, for
Text Button / Media Button / List, a set of choices. WhatsApp shows the
choices as native buttons; email has none, so each choice becomes a
link to a signed reply URL (:mod:`signed_reply_urls`) that records the
click as the customer's answer. The customer can also just reply with
the option's name or number — the node handlers match the first line
of an email reply.

The body arrives through :func:`channel_bridge.render_variables`, which
HTML-escapes substituted values on the email channel. It is unescaped
once here so the plain-text part reads naturally and the HTML part is
escaped exactly once.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from dataclasses import dataclass

_FONT = "font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5;color:#18181b"
_BUTTON = (
    "display:inline-block;padding:10px 18px;border-radius:6px;background:#18181b;"
    "color:#ffffff;text-decoration:none;font-weight:600"
)
_MUTED = "font-size:12px;color:#71717a"
_REPLY_HINT = "You can also reply to this email with your choice."


@dataclass(frozen=True, slots=True)
class EmailChoice:
    """One clickable option — a button title or list row."""

    label: str
    url: str
    description: str | None = None
    section: str | None = None


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    text: str
    html: str


def render_bot_email(body: str, choices: Sequence[EmailChoice] = ()) -> RenderedEmail:
    """Plain-text + HTML parts for one bot message. Choices render as
    numbered links in the text part and as buttons in the HTML part,
    grouped under their section title when the list has sections."""
    plain_body = html.unescape(body or "").strip()

    text_lines = [plain_body]
    html_parts = [f'<p style="margin:0 0 16px;white-space:pre-line">{html.escape(plain_body)}</p>']

    if choices:
        text_lines.append("")
        html_parts.append('<table role="presentation" cellpadding="0" cellspacing="0" border="0">')
        current_section: str | None = None
        for number, choice in enumerate(choices, start=1):
            if choice.section and choice.section != current_section:
                current_section = choice.section
                text_lines.append(choice.section)
                html_parts.append(
                    f'<tr><td style="padding:8px 0 4px;{_MUTED};font-weight:600">'
                    f"{html.escape(choice.section)}</td></tr>"
                )
            detail = f" — {choice.description}" if choice.description else ""
            text_lines.append(f"{number}. {choice.label}{detail}\n   {choice.url}")
            description_html = (
                f'<div style="{_MUTED};padding-top:4px">{html.escape(choice.description)}</div>'
                if choice.description
                else ""
            )
            html_parts.append(
                '<tr><td style="padding:0 0 10px">'
                f'<a href="{html.escape(choice.url, quote=True)}" style="{_BUTTON}">'
                f"{html.escape(choice.label)}</a>{description_html}</td></tr>"
            )
        html_parts.append("</table>")
        text_lines.append("")
        text_lines.append(_REPLY_HINT)
        html_parts.append(f'<p style="margin:12px 0 0;{_MUTED}">{_REPLY_HINT}</p>')

    return RenderedEmail(
        text="\n".join(text_lines).strip(),
        html=f'<div style="{_FONT}">{"".join(html_parts)}</div>',
    )


__all__ = ["EmailChoice", "RenderedEmail", "render_bot_email"]
