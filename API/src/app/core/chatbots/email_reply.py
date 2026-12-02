"""Inbound email → the customer's actual reply (pure — no DB, no I/O).

An email reply carries the quoted thread and usually a signature
below the answer. Bot triggers and parked steps (Ask Question answers,
button / list choices) must only see the new text, or a stored answer
ends up holding "Thanks — Sent from my iPhone — On Tue … wrote: …".

Builds on :func:`ai_assistants.email_guardrails.strip_quoted_history`
(``>`` lines and the ``On … wrote:`` / ``From:`` / ``Original Message``
dividers) and adds what an answer must also lose: Gmail's ``On … wrote:``
header wrapped over two lines, the ``--`` signature delimiter, Outlook's
underscore rule and mobile "Sent from my …" footers. Mailgun inbound is
already stripped upstream; running it again is a no-op.
"""

from __future__ import annotations

import re

from src.app.core.ai_assistants.email_guardrails import strip_quoted_history

# Gmail wraps a long "On <date> <name> <address>" header onto a second
# line that ends in "wrote:".
_WRAPPED_QUOTE_HEADER_RE = re.compile(r"^\s*On\s.+\n.*\bwrote:\s*$", re.IGNORECASE | re.MULTILINE)

# A line that starts the signature / client footer — everything from it
# on is dropped.
_SIGNATURE_START_RE = re.compile(
    r"^(--|_{5,}|sent from my .+|get outlook for .+|sent from mail for windows.*)$",
    re.IGNORECASE,
)


def email_reply_text(body: str) -> str:
    """The new text of an email reply: quoted history and signature
    removed. Empty when the email carried nothing new."""
    wrapped = _WRAPPED_QUOTE_HEADER_RE.search(body or "")
    text = strip_quoted_history((body or "")[: wrapped.start()] if wrapped else body or "")
    kept: list[str] = []
    for line in text.splitlines():
        if _SIGNATURE_START_RE.match(line.strip()):
            break
        kept.append(line)
    return "\n".join(kept).strip()


__all__ = ["email_reply_text"]
