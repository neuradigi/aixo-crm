"""Chat runtime for AI Assistants
(``tasks/ai-assistants`` Step 9).

The orchestrator that turns a user message into a streamed assistant
reply. Invoked from two surfaces:

  * ``POST /api/v1/ai-assistants/{id}/preview`` (Step 9 operator
    preview — JWT-guarded, ``is_public=False``).
  * ``POST /api/v1/public/ai-assistants/message`` (Step 14 public
    embed — embed-key auth, ``is_public=True``).

Flow (mirrors the step spec + Attacker/Absence review findings):

  1. Load assistant + verify it can accept traffic (draft OK for
     preview, active-only for public).
  2. **Stop-keyword short-circuit** — server-enforced (Attacker H7).
     Skips the LLM entirely.
  3. **Budget-cap pre-flight** — ``charge_budget(dry_run=True)`` so
     an out-of-hours attacker can't drain the org's OpenAI budget
     even if their message would otherwise be legal.
  4. Persist the user message (inbox integration — Attacker/Absence
     H1: everything lands in ``tbl_conversations`` + ``tbl_messages``
     so human-handoff works for free). Widget / preview / email turns
     of one session share a single conversation (keyed on the session
     token) so the history below survives across requests.
  5. **History** — the last ``_HISTORY_MAX_MESSAGES`` customer-visible
     messages of the conversation, replayed as ``user`` / ``assistant``
     turns so short replies ("yes", "Mumbai", a phone number) are read
     as answers to the previous question.
  6. **Retrieve** — top-K HNSW chunks scoped to this assistant's
     knowledge, searched with the current message plus the last few
     turns (a bare "Mumbai" embeds to nothing useful on its own).
  7. **Build messages** — three roles: ``system`` = instructions;
     ``user`` with ``name='knowledge_base'`` carrying a structured
     JSON envelope of retrieved chunks (NOT delimiter-wrapped —
     Attacker C4 defence); current ``user`` = the actual message.
     When the caller can act on a handover (``handover='allowed'``)
     the model is told to end its reply with :data:`HANDOVER_MARKER`;
     the stream filter strips the marker and flips
     :attr:`ChatRuntime.handover_requested` for the caller.
  8. **Insert cost outbox row** (``pending_llm_confirm``) BEFORE the
     LLM call.
  9. Stream tokens via ``LLMClient.stream``.
 10. Poll ``request.is_disconnected()`` every 20 tokens; on true
     cancel the OpenAI stream + mark meta ``failed`` (Attacker C5:
     abandoned tabs stop billing).
 11. On completion extract usage server-side, compute cost, UPDATE
     meta to ``confirmed``, ``charge_budget(dry_run=False)``.
 12. Output sanitiser (public embeds only) — strip URLs/emails not
     on ``assistant.allowed_domains``.
 13. Persist the final assistant message + link the meta row.

Runtime is on the layered-architecture pin-test's exception list
(added in Step 5) because it opens its own transactions to
manage the cost-outbox pattern across the async LLM call boundary.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.ai_assistants import data_access as _da
from src.app.core.ai_assistants.models import AiAssistant, AiAssistantStatus
from src.app.core.ai_assistants.output_sanitizer import emails_in, sanitize_output
from src.app.core.integrations.ai import service as _budget_service
from src.app.shared.llm import LLMChunk, ProviderError, factory
from src.app.shared.llm.base import Usage
from src.app.shared.llm.pricing import cost_for

logger = logging.getLogger(__name__)

_DISCONNECT_CHECK_EVERY_N_CHUNKS = 20
_MAX_TOKENS_PER_REPLY = 1024
_TOP_K = 5
_SIMILARITY_THRESHOLD = 0.3
_EMBED_MODEL = "text-embedding-3-small"
_HISTORY_MAX_MESSAGES = 20
_HISTORY_MAX_CHARS_PER_MESSAGE = 1500
_RETRIEVAL_CONTEXT_TURNS = 3
_RETRIEVAL_MAX_CHARS_PER_TURN = 500

#: Token the model appends when it hands the chat to the human team.
#: Never reaches the customer — :class:`_HandoverMarkerFilter` strips
#: it from the stream.
HANDOVER_MARKER = "[[HANDOVER]]"

#: ``off`` — caller can't act on a handover (widget, preview, email).
#: ``allowed`` — model may hand over by appending the marker.
#: ``requested`` — the customer already asked for a human (keyword
#: match); the model only writes the acknowledgement.
HandoverMode = Literal["off", "allowed", "requested"]


@dataclass(frozen=True, slots=True)
class RuntimeChunk:
    """One event yielded by :meth:`ChatRuntime.stream_reply`."""

    type: Literal["token", "error", "done"]
    delta: str = ""
    reason: str | None = None
    # Only populated on the terminal chunk when the runtime completed
    # successfully — token counts + usd cost so the caller can log /
    # display without a separate round-trip.
    total_tokens: int | None = None
    cost_usd: Decimal | None = None


def _matches_stop_keyword(message: str, stop_keywords: list[str]) -> bool:
    lowered = message.strip().lower()
    for kw in stop_keywords:
        if not kw:
            continue
        if kw.lower() in lowered:
            return True
    return False


_RESPONSE_FORMAT_HINT = (
    "Format your reply for the question at hand — don't force one shape on every "
    "answer. Use short paragraphs for prose or a single-fact reply. Use a "
    "bulleted list ('- item') when presenting multiple items, options, or "
    "features. Use a numbered list ('1. step') for a procedure or ordered steps. "
    "Mix formats when useful (a lead sentence + a short list). "
    "Keep replies tight — no filler, no restating the question, no closing "
    "flourish. Use only channel-safe markdown: single-asterisk *bold*, "
    "single-underscore _italic_, and '-' or '1.' lists. Do NOT use "
    "**double-asterisk**, headings (#), tables, or code fences unless the user "
    "explicitly asked for code."
)

_CONVERSATION_HINT = (
    "This is an ongoing chat — the earlier messages come before the customer's "
    "latest one. Use them. Never ask again for something the customer already "
    "told you (business type, city, service, name, phone number). Read short "
    "replies such as 'yes', a city, a business type or a phone number as answers "
    "to your previous question and move the conversation forward. Answering only "
    "from the knowledge sources applies to facts about our business; it never "
    "stops you from understanding what the customer tells you about theirs. "
    "Reply in the language and script the customer writes in (Hinglish in Roman "
    "script when they write Hinglish)."
)

_HANDOVER_ALLOWED_HINT = (
    "You can hand this chat to our human team. Do it when the customer asks for "
    "a person, an agent, a phone call or a callback, or when they are frustrated "
    "or you cannot help further. To hand over, write one short message in the "
    "customer's language saying a team member will contact them soon, and end it "
    f"with the exact token {HANDOVER_MARKER} (it is removed before the customer "
    "sees it). Never say you are connecting them to someone or arranging a call "
    "without adding the token, and never ask whether they want to be connected — "
    "just hand over."
)

_HANDOVER_REQUESTED_HINT = (
    "The customer has asked to speak with our team and the team has been "
    "notified. Reply with one short message in the customer's language confirming "
    "that a team member will contact them soon. Do not ask any further questions."
)


def _history_to_turns(
    rows: list[tuple[str, str]],
    *,
    current_message: str,
) -> list[dict]:
    """Project ``(direction, text)`` rows into LLM chat turns.

    The current inbound message is already persisted by the time
    history loads (by the runtime, or upstream by the webhook), so the
    most recent customer turn with the same text is dropped — the
    caller appends the current message itself, last."""
    turns = [
        {
            "role": "user" if direction == "in" else "assistant",
            "content": text[:_HISTORY_MAX_CHARS_PER_MESSAGE],
        }
        for direction, text in rows
    ]
    current = current_message.strip()
    for i in range(len(turns) - 1, -1, -1):
        if turns[i]["role"] == "user" and turns[i]["content"].strip() == current:
            del turns[i]
            break
    return turns[-_HISTORY_MAX_MESSAGES:]


def _retrieval_query(history: list[dict], user_message: str) -> str:
    """Text embedded for the knowledge-base search: the last few turns
    plus the current message. On its own, "Mumbai" or "yes" retrieves
    nothing — together with "Meta ads for my pest-control business"
    from two turns earlier it finds the right chunks."""
    recent = [
        t["content"][:_RETRIEVAL_MAX_CHARS_PER_TURN] for t in history[-_RETRIEVAL_CONTEXT_TURNS:]
    ]
    return "\n".join([*recent, user_message])


class _HandoverMarkerFilter:
    """Strips :data:`HANDOVER_MARKER` out of a token stream.

    The marker can arrive split across chunks (``"[[HAND"`` +
    ``"OVER]]"``), so any tail that could still grow into the marker is
    held back until the next chunk (or :meth:`flush`) settles it."""

    def __init__(self) -> None:
        self._pending = ""
        self.found = False

    def feed(self, delta: str) -> str:
        self._pending += delta
        if HANDOVER_MARKER in self._pending:
            self.found = True
            self._pending = self._pending.replace(HANDOVER_MARKER, "")
        hold = 0
        for n in range(min(len(HANDOVER_MARKER) - 1, len(self._pending)), 0, -1):
            if HANDOVER_MARKER.startswith(self._pending[-n:]):
                hold = n
                break
        cut = len(self._pending) - hold
        out, self._pending = self._pending[:cut], self._pending[cut:]
        return out

    def flush(self) -> str:
        out, self._pending = self._pending, ""
        return out


def _build_messages(
    *,
    assistant: AiAssistant,
    user_message: str,
    retrieved_chunks: list[dict],
    lead_capture_ask: str | None = None,
    history: list[dict] | None = None,
    handover: HandoverMode = "off",
) -> list[dict]:
    """Assemble the ``messages`` payload for the LLM.

    Order matters:
      * system prompt (verbatim, no wrapping — Attacker C4 defence)
      * response-format hint (universal): tells the model to pick the
        best structure per question (prose / bullets / numbered steps)
        and stick to WhatsApp-safe markdown so the same reply renders
        cleanly across WhatsApp / email / widget.
      * conversation hint (universal): use the earlier turns, don't
        re-ask, reply in the customer's language.
      * OPTIONAL handover hint — how to hand over (``allowed``) or the
        acknowledgement to write (``requested``).
      * OPTIONAL Step-16 lead-capture ask injected as a second
        system message so the model weaves the ask into its reply
        without disturbing the operator's instructions.
      * earlier conversation turns (``user`` / ``assistant``).
      * knowledge-base envelope (only when non-empty) as a
        ``role='user'`` message with ``name='knowledge_base'`` and a
        JSON body. Structured envelope, not string delimiters — the
        model sees data, not markup. Sits right before the current
        message so it is read as context for this turn.
      * current user message.
    """
    messages: list[dict] = []
    if assistant.instructions:
        messages.append({"role": "system", "content": assistant.instructions})
    messages.append({"role": "system", "content": _RESPONSE_FORMAT_HINT})
    messages.append({"role": "system", "content": _CONVERSATION_HINT})
    if handover == "allowed":
        messages.append({"role": "system", "content": _HANDOVER_ALLOWED_HINT})
    elif handover == "requested":
        messages.append({"role": "system", "content": _HANDOVER_REQUESTED_HINT})
    if lead_capture_ask:
        # Second system message rather than concatenating so an
        # audit-log reader can see the ask separately from the
        # operator's baseline prompt.
        messages.append(
            {
                "role": "system",
                "content": (
                    "In your next reply, alongside answering the user's "
                    "question, naturally ask for their email address so we "
                    "can follow up. Phrase it as: "
                    f'"{lead_capture_ask}"'
                ),
            }
        )
    messages.extend(history or [])
    if retrieved_chunks:
        envelope = {
            "sources": [
                {"id": str(c["chunk_id"]), "text": c["text"]}
                for c in retrieved_chunks
                if float(c.get("score", 0)) >= _SIMILARITY_THRESHOLD
            ],
        }
        if envelope["sources"]:
            messages.append(
                {
                    "role": "user",
                    "name": "knowledge_base",
                    "content": json.dumps(envelope),
                }
            )
    messages.append({"role": "user", "content": user_message})
    return messages


class ChatRuntime:
    """Chat orchestrator. One instance per request/preview call.

    The runtime is stateful across the async generator lifetime:
    session, assistant, conversation, and message-meta id are all
    captured on ``self`` so a mid-stream disconnect check can find
    the meta row to update.
    """

    def __init__(
        self,
        *,
        db: AsyncSession,
        org_id: uuid.UUID,
        assistant_id: uuid.UUID,
        user_message: str,
        session_token: str,
        is_public: bool,
        is_disconnected: Callable[[], bool] | None = None,
        embed_key_id: uuid.UUID | None = None,
        existing_conversation_id: uuid.UUID | None = None,
        handover: HandoverMode = "off",
    ) -> None:
        self._db = db
        self._org_id = org_id
        self._assistant_id = assistant_id
        self._user_message = user_message
        self._session_token = session_token
        self._is_public = is_public
        self._handover = handover
        self._marker_filter = _HandoverMarkerFilter()
        # tasks/ai-assistants-omnichannel Step 5b — when the caller
        # already owns a live conversation (WhatsApp inbound, future
        # Email inbound), pass its id here and the runtime reuses it
        # instead of minting a fresh ai_widget conversation. Widget
        # path keeps ``None`` and the legacy create-fresh behaviour.
        self._existing_conversation_id = existing_conversation_id
        # Step 14 — public router passes its embed_key_id so
        # revoke-now can walk the SseStreamRegistry + cancel this
        # stream mid-flight. Preview flows leave it None.
        self._embed_key_id = embed_key_id
        _client_disconnect = is_disconnected or (lambda: False)
        if embed_key_id is not None:
            # Wrap the ASGI disconnect check with a registry poll so
            # an operator revoke-now closes this stream on the next
            # tick without the runtime needing to know about revoke.
            from src.app.core.ai_assistants.sse_registry import registry as _sse_registry

            def _combined() -> bool:
                if _client_disconnect():
                    return True
                return _sse_registry.is_cancelled(
                    embed_key_id=embed_key_id,
                    session_token=session_token,
                )

            self._is_disconnected = _combined
        else:
            self._is_disconnected = _client_disconnect

        self._assistant: AiAssistant | None = None
        self._conversation_id: uuid.UUID | None = None
        self._assistant_message_id: uuid.UUID | None = None
        self._retrieved_chunk_ids: list[uuid.UUID] = []

    @property
    def assistant_message_id(self) -> uuid.UUID | None:
        """The Message row id the runtime persisted for the assistant
        turn (populated after step 6 of ``stream_reply``). Exposed so
        the omnichannel dispatcher (WhatsApp / Email) can patch the
        row with channel-transport metadata (wamid, adapter_ref, AI
        author payload) after ``adapter.send`` returns, instead of
        inserting a second outbound row and duplicating the bubble."""
        return self._assistant_message_id

    @property
    def handover_requested(self) -> bool:
        """True once the reply hands the chat to the human team — the
        caller asked for it (``handover='requested'``) or the model
        appended :data:`HANDOVER_MARKER`. The caller owns the follow-up
        (pause AI, assign, notify); the runtime only reports it."""
        return self._handover == "requested" or self._marker_filter.found

    # --- Guards ------------------------------------------------------

    def _disconnect_reason(self) -> str:
        """Distinguish an operator revoke from a client disconnect.
        The public router registers the stream in
        :mod:`~core.ai_assistants.sse_registry`; a matching
        ``cancel_by_embed_key`` flip is the revoke signal. Anything
        else is a plain client disconnect."""
        if self._embed_key_id is not None:
            from src.app.core.ai_assistants.sse_registry import (
                registry as _sse_registry,
            )

            if _sse_registry.is_cancelled(
                embed_key_id=self._embed_key_id,
                session_token=self._session_token,
            ):
                return "embed_key_revoked"
        return "client_disconnect"

    async def _load_assistant(self) -> AiAssistant:
        row = await _da.get_assistant_by_id(self._db, self._assistant_id)
        if row is None:
            raise ValueError("assistant not found")
        self._assistant = row
        return row

    def _fallback_message(self) -> str:
        return (self._assistant.fallback_message if self._assistant else None) or (
            "I'm sorry, I can't help with that right now."
        )

    # --- Persistence -------------------------------------------------

    async def _create_conversation(self) -> uuid.UUID:
        """Resolve the conversation this turn belongs to.

        tasks/ai-assistants-omnichannel Step 5b — when the caller
        supplied ``existing_conversation_id``, reuse it instead of
        creating a new ``ai_widget`` conversation. Used by WhatsApp
        (and future Email) inbound where the conversation already
        exists in the shared inbox.

        Otherwise every turn carrying the same session token (widget
        visitor, preview pane, email thread, bot run) lands on one
        ``ai_widget`` conversation — created on the first turn — so
        the history replay sees the whole session."""
        if self._existing_conversation_id is not None:
            self._conversation_id = self._existing_conversation_id
            return self._existing_conversation_id
        external_id = f"{'preview' if not self._is_public else 'widget'}:{self._session_token}"
        cid = await _da.find_ai_widget_conversation_id(
            self._db,
            org_id=self._org_id,
            external_id=external_id,
        )
        if cid is None:
            cid = await _da.create_ai_widget_conversation(
                self._db,
                org_id=self._org_id,
                external_id=external_id,
            )
        self._conversation_id = cid
        return cid

    async def _persist_user_turn(self) -> None:
        assert self._conversation_id is not None
        # When the caller passed an existing conversation (WhatsApp /
        # Email inbound path), the inbound customer message has ALREADY
        # been persisted upstream by ``conversations.service.receive_
        # webhook``. Re-inserting it here creates a duplicate row with
        # channel_message_id=NULL — the wamid-populated row and the
        # NULL-wamid row coexist and the AI ends up firing one reply
        # per duplicate on subsequent turns. Skip the write in that
        # mode; runtime still builds context from the existing rows
        # via the conversation-history query.
        if self._existing_conversation_id is not None:
            return
        await _da.insert_user_message(
            self._db,
            org_id=self._org_id,
            conversation_id=self._conversation_id,
            text_body=self._user_message,
        )

    async def _count_user_turns(self) -> int:
        """How many user-direction messages are on this conversation
        including the freshly-persisted current one. Used by the
        turn-N lead-capture ask trigger in Step 16."""
        from sqlalchemy import text as _sql_text

        assert self._conversation_id is not None
        result = await self._db.execute(
            _sql_text(
                """
                SELECT COUNT(*)
                FROM tbl_messages
                WHERE conversation_id = :conv_id
                  AND direction = 'in'
                """
            ),
            {"conv_id": str(self._conversation_id)},
        )
        return int(result.scalar_one() or 0)

    async def _load_history(self) -> list[dict]:
        """Earlier turns of this conversation as LLM chat messages,
        current inbound excluded (it goes last, verbatim)."""
        assert self._conversation_id is not None
        rows = await _da.list_recent_conversation_turns(
            self._db,
            conversation_id=self._conversation_id,
            limit=_HISTORY_MAX_MESSAGES + 1,
        )
        return _history_to_turns(rows, current_message=self._user_message)

    async def _persist_assistant_reply_and_meta_pending(self, model: str) -> None:
        """Persist the empty assistant message row + the pending
        meta row so the outbox is initialised BEFORE the LLM call.
        The message text stays empty until the stream completes;
        the meta row captures the pending cost accounting."""
        assert self._conversation_id is not None
        assert self._assistant is not None
        msg_id = await _da.insert_assistant_message(
            self._db,
            org_id=self._org_id,
            conversation_id=self._conversation_id,
            text_body="",
        )
        await _da.insert_message_meta_pending(
            self._db,
            message_id=msg_id,
            org_id=self._org_id,
            assistant_id=self._assistant.id,
            model=model,
        )
        self._assistant_message_id = msg_id

    # --- Fallback yield ----------------------------------------------

    async def _yield_fallback_and_persist(
        self,
        reason: str,
    ) -> AsyncIterator[RuntimeChunk]:
        """Common tail for stop-keyword / budget-cap / retrieval-empty
        branches: persist the conversation + fallback text, then yield
        one token chunk + one error chunk + a done chunk. Callers
        commit before awaiting."""
        fallback = self._fallback_message()
        cid = await self._create_conversation()
        await self._persist_user_turn()
        # Exposed via ``assistant_message_id`` so a channel caller
        # patches this row with its transport receipt instead of
        # inserting a second bubble for the same fallback text.
        self._assistant_message_id = await _da.insert_assistant_message(
            self._db,
            org_id=self._org_id,
            conversation_id=cid,
            text_body=fallback,
        )
        await self._db.commit()
        yield RuntimeChunk(type="token", delta=fallback)
        yield RuntimeChunk(type="error", reason=reason)
        yield RuntimeChunk(type="done", total_tokens=0, cost_usd=Decimal("0"))

    # --- Main entrypoint --------------------------------------------

    async def stream_reply(self) -> AsyncIterator[RuntimeChunk]:
        # Step 14 — register in the SSE registry so revoke-now can
        # cancel this stream mid-flight. Deregistration happens in
        # the finally block below. Registry is a no-op no-cost dict
        # write when embed_key_id is None (preview flow).
        if self._embed_key_id is not None:
            from src.app.core.ai_assistants.sse_registry import registry as _sse_registry

            _sse_registry.register(
                embed_key_id=self._embed_key_id,
                session_token=self._session_token,
            )

        try:
            async for chunk in self._stream_reply_impl():
                yield chunk
        finally:
            if self._embed_key_id is not None:
                from src.app.core.ai_assistants.sse_registry import (
                    registry as _sse_registry,
                )

                _sse_registry.deregister(
                    embed_key_id=self._embed_key_id,
                    session_token=self._session_token,
                )

    async def _stream_reply_impl(self) -> AsyncIterator[RuntimeChunk]:
        assistant = await self._load_assistant()

        # Draft assistants only accept preview traffic — a public
        # widget hitting a draft would leak the state to end-users.
        if self._is_public and assistant.status != AiAssistantStatus.active:
            async for chunk in self._yield_fallback_and_persist("assistant_not_active"):
                yield chunk
            return

        # 1. Stop-keyword short-circuit.
        if _matches_stop_keyword(self._user_message, list(assistant.stop_keywords or [])):
            async for chunk in self._yield_fallback_and_persist("stop_keyword_matched"):
                yield chunk
            return

        # 2. Budget-cap pre-flight (Attacker C5 defence).
        allowed, reason = await _budget_service.charge_budget(
            self._db,
            org_id=self._org_id,
            cost_usd=Decimal("0"),
            dry_run=True,
        )
        if not allowed:
            async for chunk in self._yield_fallback_and_persist(reason or "budget_cap_hit"):
                yield chunk
            return

        # 3. Persist the user turn + create conversation.
        await self._create_conversation()
        await self._persist_user_turn()

        # 3b. Step 16 — auto-lead-capture. Runs BEFORE the LLM call
        # so a fresh Contact linkage lands on the conversation row
        # before any Analytics query fires; also so a bad email
        # regex hit surfaces in a way the operator can see quickly.
        # Fail-soft — helper swallows its own exceptions so a lead-
        # pipeline hiccup never blocks the chat reply.
        current_turn = await self._count_user_turns()
        await _capture_lead_if_matched(
            self._db,
            assistant=assistant,
            conversation_id=self._conversation_id,
            user_message=self._user_message,
        )
        # Decide whether this turn triggers the ``ask_at_turn`` prompt
        # injection. Runtime bumps ``current_turn`` per user message;
        # the ask fires exactly once when the turn count matches.
        ask_message = _resolve_ask_message(assistant, current_turn=current_turn)

        # 3c. Earlier turns — the model reads "yes" / "Mumbai" / a
        # phone number as the answer to its own previous question.
        history = await self._load_history()

        # 4. Embed the user message (plus the last few turns) for
        # retrieval. If embed fails, fall back to prompt-only
        # (retrieval is best-effort — we never let a knowledge-store
        # hiccup block the assistant).
        llm = factory("openai", db=self._db, org_id=self._org_id, key_id=assistant.key_id)
        retrieved: list[dict] = []
        try:
            vectors = await llm.embed(
                [_retrieval_query(history, self._user_message)], model=_EMBED_MODEL
            )
            if vectors:
                retrieved = await _da.retrieve_chunks_for_assistant(
                    self._db,
                    org_id=self._org_id,
                    assistant_id=assistant.id,
                    query_embedding=vectors[0],
                    top_k=_TOP_K,
                )
        except ProviderError as exc:
            logger.warning(
                "ai_assistants.runtime embed_failed org=%s assistant=%s err=%s",
                self._org_id,
                assistant.id,
                exc,
            )

        self._retrieved_chunk_ids = [
            uuid.UUID(str(c["chunk_id"]))
            for c in retrieved
            if float(c.get("score", 0)) >= _SIMILARITY_THRESHOLD
        ]

        # 5. Build the messages payload (structured envelope for
        # retrieved chunks — no delimiter concatenation).
        messages = _build_messages(
            assistant=assistant,
            user_message=self._user_message,
            retrieved_chunks=retrieved,
            lead_capture_ask=ask_message,
            history=history,
            handover=self._handover,
        )

        # 6. Insert the outbox meta row + empty assistant message
        # BEFORE the LLM call. If the DB write fails after the
        # LLM succeeds (Absence #4), the reconcile job (Step 17)
        # picks up the orphaned pending row.
        await self._persist_assistant_reply_and_meta_pending(assistant.model)
        await self._db.commit()

        # 7. Stream from the provider. Accumulator captures the
        # complete reply for post-stream sanitiser + persistence.
        acc_parts: list[str] = []
        final_usage: Usage | None = None
        finish_reason: str | None = None
        chunks_since_disconnect_check = 0
        try:
            async for chunk in llm.stream(
                messages,
                model=assistant.model,
                temperature=float(assistant.temperature),
                max_tokens=_MAX_TOKENS_PER_REPLY,
            ):
                if isinstance(chunk, LLMChunk):
                    visible = self._marker_filter.feed(chunk.delta) if chunk.delta else ""
                    if visible:
                        acc_parts.append(visible)
                        yield RuntimeChunk(type="token", delta=visible)
                    if chunk.usage is not None:
                        final_usage = chunk.usage
                    if chunk.finish_reason is not None:
                        finish_reason = chunk.finish_reason
                chunks_since_disconnect_check += 1
                if chunks_since_disconnect_check >= _DISCONNECT_CHECK_EVERY_N_CHUNKS:
                    chunks_since_disconnect_check = 0
                    if self._is_disconnected():
                        # Distinguish operator revoke from a client
                        # disconnect so the widget can surface a
                        # useful message ("this bot was disabled")
                        # rather than "you disconnected".
                        reason_code = self._disconnect_reason()
                        assert self._assistant_message_id is not None
                        await _da.update_message_meta_failed(
                            self._db,
                            message_id=self._assistant_message_id,
                            provider_error=reason_code,
                        )
                        await self._db.commit()
                        yield RuntimeChunk(type="error", reason=reason_code)
                        yield RuntimeChunk(
                            type="done",
                            total_tokens=(final_usage.total_tokens if final_usage else 0),
                            cost_usd=Decimal("0"),
                        )
                        return
        except ProviderError as exc:
            assert self._assistant_message_id is not None
            await _da.update_message_meta_failed(
                self._db,
                message_id=self._assistant_message_id,
                provider_error=str(exc),
            )
            await self._db.commit()
            fallback = self._fallback_message()
            yield RuntimeChunk(type="token", delta=fallback)
            yield RuntimeChunk(type="error", reason="provider_error")
            yield RuntimeChunk(type="done", total_tokens=0, cost_usd=Decimal("0"))
            return

        # Release any tail the marker filter held back ("[" that never
        # became the marker).
        tail = self._marker_filter.flush()
        if tail:
            acc_parts.append(tail)
            yield RuntimeChunk(type="token", delta=tail)

        # 8. Compute cost server-side from the usage OpenAI returned
        # (never trust client-reported usage — Attacker M7).
        usage = final_usage or Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0)
        cost = cost_for(usage, assistant.model)

        # 9. Assemble the final reply + optionally sanitise for
        # public embeds. Preview mode gets the raw reply so the
        # operator sees exactly what the model produced.
        full_reply = "".join(acc_parts).strip()
        if self._is_public and assistant.output_sanitizer_enabled:
            # Addresses the customer wrote themselves may be echoed back.
            customer_emails = emails_in(
                [t["content"] for t in history if t.get("role") == "user"] + [self._user_message]
            )
            full_reply = sanitize_output(
                full_reply,
                list(assistant.allowed_domains or []),
                customer_emails=customer_emails,
            )

        # 10. Persist the sanitised reply text onto the assistant
        # message row + confirm the outbox row.
        assert self._assistant_message_id is not None
        assert self._conversation_id is not None
        # Update the assistant-message row with the accumulated text.
        # Cross-module UPDATE — allowed because it's a plain write
        # into a single row we just inserted, and there's no
        # business rule on the conversations service that would
        # otherwise fire.
        from sqlalchemy import update as _update

        from src.app.core.conversations.models import Message

        stmt = (
            _update(Message).where(Message.id == self._assistant_message_id).values(text=full_reply)
        )
        await self._db.execute(stmt)
        await _da.update_message_meta_confirmed(
            self._db,
            message_id=self._assistant_message_id,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            cost_usd=cost,
            retrieved_chunk_ids=self._retrieved_chunk_ids,
        )
        await self._db.commit()

        # 11. Charge the budget for the actual cost.
        await _budget_service.charge_budget(
            self._db,
            org_id=self._org_id,
            cost_usd=cost,
            dry_run=False,
        )

        yield RuntimeChunk(
            type="done",
            total_tokens=usage.total_tokens,
            cost_usd=cost,
        )
        _ = finish_reason  # captured for observability; not surfaced in v1.
        _ = datetime.now(UTC)  # keep import used


# --- Step 16 — lead-capture helpers (module-level so tests can
# monkey-patch _capture_lead_if_matched without touching the class).


async def _capture_lead_if_matched(
    db: AsyncSession,
    *,
    assistant: AiAssistant,
    conversation_id: uuid.UUID | None,
    user_message: str,
) -> None:
    """Delegate to :mod:`.lead_capture` and swallow any exception —
    lead capture is a nice-to-have; a hiccup in the lead pipeline
    should NEVER break the chat reply the visitor is waiting for."""
    if conversation_id is None:
        return
    from src.app.core.ai_assistants.lead_capture import capture_lead_from_message

    try:
        await capture_lead_from_message(
            db,
            assistant=assistant,
            conversation_id=conversation_id,
            user_message=user_message,
        )
    except Exception:  # pragma: no cover — fail-soft catch-all
        logger.exception(
            "ai_assistants.runtime lead_capture_crashed assistant=%s conv=%s",
            assistant.id,
            conversation_id,
        )


def _resolve_ask_message(assistant: AiAssistant, *, current_turn: int) -> str | None:
    """Return the ask-at-turn injection text when this turn matches
    the assistant's configured trigger turn; ``None`` otherwise."""
    from src.app.core.ai_assistants.lead_capture import (
        ask_message_for,
        should_ask_at_turn,
    )

    if not should_ask_at_turn(assistant, current_turn=current_turn):
        return None
    return ask_message_for(assistant)


async def reply_once(
    *,
    db: AsyncSession,
    org_id: uuid.UUID,
    assistant_id: uuid.UUID,
    user_message: str,
    session_token: str,
    is_public: bool = False,
) -> str:
    """Non-streaming helper used by chatbot AI-nodes and any caller
    that just wants the final reply text. Runs the same pipeline as
    :meth:`ChatRuntime.stream_reply` and accumulates every ``token``
    chunk. Returns the fallback message when the runtime yields an
    ``error`` chunk.
    """
    runtime = ChatRuntime(
        db=db,
        org_id=org_id,
        assistant_id=assistant_id,
        user_message=user_message,
        session_token=session_token,
        is_public=is_public,
    )
    parts: list[str] = []
    async for chunk in runtime.stream_reply():
        if chunk.type == "token":
            parts.append(chunk.delta)
    return "".join(parts).strip()


__all__ = ["HANDOVER_MARKER", "ChatRuntime", "HandoverMode", "RuntimeChunk", "reply_once"]
