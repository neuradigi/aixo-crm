"""Handover-keyword detection for AI conversations
(``tasks/ai-assistants-omnichannel`` Step 5).

Every channel that runs an AI reply pipeline (widget, WhatsApp, email,
and future Instagram/Messenger) checks the customer's inbound text
against this list BEFORE calling the LLM. A match short-circuits the
LLM roundtrip, auto-pauses the conversation, and appends a system
marker message so the transcript records why AI stepped back.

Extracted from ``core/integrations/whatsapp/ai_handler.py`` so the
same keyword semantics apply on every channel — before Step 5 the
detection was WhatsApp-only.

The default list covers English plus the Hinglish / Hindi ways
customers actually ask for a person or a call ("mujhe call karo",
"human agent se connect karwao") — no idioms, no punctuation. Orgs
extend it via their WhatsApp ``ai_handover_keywords`` setting; callers
pass those as ``extra_keywords`` and ``matches`` merges them with the
defaults. Fuzzier requests are left to the model, which signals a
handover through :data:`~core.ai_assistants.runtime.HANDOVER_MARKER`.
"""

from __future__ import annotations

from collections.abc import Iterable

# Base list — short, unambiguous, works out of the box for any org
# that hasn't customised keywords. Case-insensitive substring match,
# so ``"Please, can I talk to a human being?"`` matches
# ``"talk to a human"``. Hinglish entries carry the common spellings
# ("karo" / "kro", "karwao" / "krwao") since customers type both.
DEFAULT_HANDOVER_KEYWORDS: frozenset[str] = frozenset(
    {
        # English
        "talk to human",
        "talk to a human",
        "talk to someone",
        "human please",
        "human agent",
        "real person",
        "agent please",
        "speak to agent",
        "speak to an agent",
        "speak to a person",
        "stop bot",
        "not a bot",
        "call me",
        "call back",
        "callback",
        "customer care",
        # Hinglish (Roman script)
        "call karo",
        "call kro",
        "call kar do",
        "call kardo",
        "call krdo",
        "call kijiye",
        "call karwao",
        "call krwao",
        "call pe baat",
        "phone karo",
        "phone kro",
        "human se",
        "insaan se",
        "agent se",
        "team se baat",
        "baat karwao",
        "baat krwao",
        "connect karwao",
        "connect krwao",
        # Hindi (Devanagari)
        "कॉल करो",
        "कॉल करें",
        "इंसान से",
    }
)


def matches(text: str | None, *, extra_keywords: Iterable[str] | None = None) -> bool:
    """True iff ``text`` contains any keyword from the default list OR
    the operator-supplied ``extra_keywords``. Case-insensitive substring
    match. Empty / None text → False. Blank keyword strings are
    ignored (guards against a stray empty entry in
    ``ai_handover_keywords``)."""
    if not text:
        return False
    lowered = text.lower()
    combined: list[str] = [k for k in DEFAULT_HANDOVER_KEYWORDS if k]
    if extra_keywords:
        combined.extend(k for k in extra_keywords if k)
    return any(kw.lower() in lowered for kw in combined)


__all__ = ["DEFAULT_HANDOVER_KEYWORDS", "matches"]
