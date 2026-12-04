"""Channel-agnostic AI-dispatch entry point
(``tasks/ai-assistants-omnichannel`` Step 5).

Every inbound channel routes through one function per channel here
so the "should AI answer?" decision lives in exactly one place:

  * Is a bound assistant configured for this org + channel?
  * Is the conversation currently paused (a human took over)?
  * Did the customer's message contain a handover keyword?

Only when ALL three gates pass do we delegate to the channel-specific
reply pipeline. This preserves the existing WhatsApp reply behaviour
while introducing the ``bound_channels`` + ``ai_paused`` guards that
Steps 1-4 built the state for.

Widget path (public embed) is unchanged in Step 5 — it already runs
through :class:`~core.ai_assistants.runtime.ChatRuntime` end-to-end
with its own session semantics; unifying it here is a follow-up
(refactor ``ChatRuntime`` to accept a ``ChannelContext``).

Email inbound was stubbed in Step 5 (guardrail-only), then wired
end-to-end here: guardrail + bound-assistant resolution +
:func:`_run_ai_email_reply` which invokes
:func:`~core.ai_assistants.runtime.reply_once` for the LLM turn
and hands the composed thread to
:func:`~core.conversations.adapters.email.send_email` for outbound
dispatch (SMTP or OAuth, whichever the org has configured). Gated
by ``config.AI_EMAIL_INBOUND_ENABLED`` — keep off until an org
binds an assistant to the ``email`` channel.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.ai_assistants import data_access as _da
from src.app.core.ai_assistants import email_guardrails, handover
from src.app.core.ai_assistants.models import AiAssistantChannel
from src.app.core.conversations.models import Conversation

logger = logging.getLogger(__name__)


async def route_whatsapp_inbound(
    session: AsyncSession,
    *,
    conversation: Conversation,
    inbound_text: str | None,
) -> None:
    """Called from ``conversations/service.py::receive_webhook`` for
    every inbound WhatsApp message. Never raises into the caller —
    AI failures must not surface as webhook 5xx (Meta would retry).

    Gate order:

      1. ``conversation.ai_paused=true`` → return silently. Human is
         already handling the thread; do not send an AI reply.
      2. Assistant bound to the ``whatsapp`` channel for this org →
         :func:`run_whatsapp_ai_turn` answers via the shared
         ``ChatRuntime`` and owns the handover (keyword match or the
         model's own decision → acknowledgement + pause + assign +
         notify).
      3. No bound assistant + handover keyword match → auto-pause the
         conversation + return silently. The system marker message
         records the reason.
      4. No bound assistant BUT the org still has the legacy
         ``ai_handling=true`` flag on the conversation → fall through
         to the legacy path for backward-compat until the flag is
         retired in a future track.
      5. Otherwise → silent skip. Human-only conversation.
    """
    # Refresh: caller may not have re-read after the inbound INSERT.
    await session.refresh(conversation)

    logger.warning(
        "ai_dispatch.whatsapp entered conv=%s org=%s paused=%s handling=%s",
        conversation.id,
        conversation.org_id,
        conversation.ai_paused,
        conversation.ai_handling,
    )

    if conversation.ai_paused:
        logger.warning("ai_dispatch.whatsapp skipped conv=%s reason=paused", conversation.id)
        return

    bound = await _da.find_active_assistant_bound_to_channel(
        session,
        channel=AiAssistantChannel.whatsapp.value,
    )
    logger.warning(
        "ai_dispatch.whatsapp bound_assistant=%s",
        bound.id if bound is not None else None,
    )

    if bound is not None:
        # Step 5b — new-style BYOK path. The bound assistant's own
        # prompt / knowledge base / model choice answers the message,
        # via the shared ``ChatRuntime``. Legacy delegate only kicks
        # in when the org hasn't bound an assistant to WhatsApp yet.
        try:
            logger.warning(
                "ai_dispatch.whatsapp byok invoking conv=%s assistant=%s",
                conversation.id,
                bound.id,
            )
            await run_whatsapp_ai_turn(
                session,
                conversation=conversation,
                assistant_id=bound.id,
                inbound_text=inbound_text or "",
                is_public=True,
                source="byok_whatsapp",
            )
            logger.warning(
                "ai_dispatch.whatsapp byok completed conv=%s assistant=%s",
                conversation.id,
                bound.id,
            )
        except Exception:  # pragma: no cover — defensive
            logger.exception(
                "ai_dispatch.whatsapp byok failed conv=%s assistant=%s",
                conversation.id,
                bound.id,
            )
        return

    if handover.matches(inbound_text, extra_keywords=await _org_handover_keywords(session)):
        try:
            from src.app.core.conversations.service import apply_auto_pause

            await apply_auto_pause(
                session,
                conversation=conversation,
                actor_user_id=None,
                reason="handover_keyword",
            )
            await session.commit()
        except Exception:  # pragma: no cover — defensive
            logger.exception(
                "ai_dispatch.handover_pause failed conv=%s",
                conversation.id,
            )
        return

    if not conversation.ai_handling:
        # Neither the new-style binding nor the legacy per-conversation
        # flag is set — this is a human-only conversation for this org.
        return

    # Legacy fallback — org still on the pre-omnichannel `ai_handling`
    # flag, no bound assistant. Delegates to the org-level generic
    # AI handler. Retire once every org migrates to a bound assistant.
    try:
        from src.app.core.integrations.whatsapp.ai_handler import (
            dispatch_ai_response,
        )

        await dispatch_ai_response(
            session,
            conversation=conversation,
            inbound_text=inbound_text,
        )
    except Exception:  # pragma: no cover — defensive
        logger.exception(
            "ai_dispatch.whatsapp legacy delegate failed conv=%s",
            conversation.id,
        )


async def _org_handover_keywords(session: AsyncSession) -> list[str]:
    """The operator's extra handover phrases (WhatsApp automation
    settings → ``ai_handover_keywords``), merged with the defaults by
    :func:`handover.matches`. Empty when WhatsApp isn't connected or
    the lookup fails — the defaults still apply."""
    from src.app.core.integrations.whatsapp.connect import get_active_config

    try:
        bundle = await get_active_config(session)
    except Exception:  # pragma: no cover — defensive
        logger.exception("ai_dispatch.handover_keywords lookup failed")
        return []
    if bundle is None:
        return []
    return list(bundle[1].ai_handover_keywords or [])


async def run_whatsapp_ai_turn(
    session: AsyncSession,
    *,
    conversation: Conversation,
    assistant_id: uuid.UUID,
    inbound_text: str,
    is_public: bool,
    source: str,
) -> bool:
    """One AI turn on a live WhatsApp conversation: run ``ChatRuntime``
    against the conversation (so it sees the full thread history),
    send the reply via the WhatsApp adapter, and hand the thread to the
    team when needed. Shared by the bound-assistant dispatch (Step 5b)
    and the chatbot *Assign AI Assistant* node.

    Handover fires when the inbound matches a handover keyword (the
    model then only writes the acknowledgement) or when the model ends
    its reply with the handover marker. Either way the acknowledgement
    goes out first, then :func:`conversations.service.hand_over_to_team`
    pauses AI, assigns and notifies.

    ``source`` lands on the outbound row's payload for attribution.
    Returns True when the conversation was handed to the team.

    Keeps the runtime's transport-agnostic contract: the runtime just
    yields token chunks; this function collects them and hands the
    full text to the WhatsApp adapter."""
    from src.app.core.ai_assistants.runtime import ChatRuntime
    from src.app.core.conversations.service import hand_over_to_team

    keyword_hit = handover.matches(
        inbound_text, extra_keywords=await _org_handover_keywords(session)
    )
    runtime = ChatRuntime(
        db=session,
        org_id=conversation.org_id,
        assistant_id=assistant_id,
        user_message=inbound_text,
        session_token=f"wa:{conversation.id}",
        is_public=is_public,
        existing_conversation_id=conversation.id,
        handover="requested" if keyword_hit else "allowed",
    )

    full_reply: list[str] = []
    async for chunk in runtime.stream_reply():
        if chunk.type == "token" and chunk.delta:
            full_reply.append(chunk.delta)
    text = "".join(full_reply).strip()
    if text:
        await _send_whatsapp_ai_reply(
            session,
            conversation=conversation,
            assistant_id=assistant_id,
            assistant_message_id=runtime.assistant_message_id,
            text=text,
            source=source,
        )

    if not runtime.handover_requested:
        return False
    return await hand_over_to_team(
        session,
        conversation=conversation,
        reason="handover_keyword" if keyword_hit else "ai_handover",
        customer_text=inbound_text,
    )


async def _send_whatsapp_ai_reply(
    session: AsyncSession,
    *,
    conversation: Conversation,
    assistant_id: uuid.UUID,
    assistant_message_id: uuid.UUID | None,
    text: str,
    source: str,
) -> None:
    """Send an AI reply over WhatsApp and attach the transport receipt
    to the runtime's assistant-message row. Silent skip when WhatsApp
    isn't connected for the org."""
    from datetime import UTC, datetime

    from src.app.core.conversations.adapters.whatsapp import (
        WhatsAppNotConnected,
        resolve_whatsapp_adapter,
    )
    from src.app.core.conversations.models import Message, MessageDirection

    try:
        adapter = await resolve_whatsapp_adapter(session)
    except WhatsAppNotConnected:
        logger.info(
            "ai_dispatch.whatsapp skipped send conv=%s reason=wa_not_connected",
            conversation.id,
        )
        return

    ref = await adapter.send(
        org_id=conversation.org_id,
        external_id=conversation.external_id,
        text=text,
        attachments=[],
    )
    now = datetime.now(UTC)
    sent_at = ref.sent_at or now
    # Patch the runtime's assistant message row with WhatsApp transport
    # metadata (wamid, adapter_ref, AI author payload) instead of
    # inserting a second outbound. Two writes were producing duplicate
    # bubbles ("Hello! How can I assist you today?" appeared twice) —
    # once from the runtime's empty-then-UPDATE-with-text row, once
    # from this insert. The runtime's row already carries the final
    # rendered text (runtime step 10); we just need to attach the
    # transport receipt.
    from sqlalchemy import update as _update

    if assistant_message_id is None:
        # Defensive — the runtime always populates this after a
        # successful stream. If ever None, fall back to inserting the
        # row so we don't lose the outbound bubble.
        session.add(
            Message(
                org_id=conversation.org_id,
                conversation_id=conversation.id,
                direction=MessageDirection.out,
                sender_user_id=None,
                text=text,
                attachments=[],
                channel_message_id=ref.channel_message_id,
                payload={
                    "author": "ai",
                    "assistant_id": str(assistant_id),
                    "adapter_ref": ref.channel_message_id,
                    "source": source,
                },
                sent_at=sent_at,
            )
        )
    else:
        await session.execute(
            _update(Message)
            .where(Message.id == assistant_message_id)
            .values(
                channel_message_id=ref.channel_message_id,
                payload={
                    "author": "ai",
                    "assistant_id": str(assistant_id),
                    "adapter_ref": ref.channel_message_id,
                    "source": source,
                },
                sent_at=sent_at,
            )
        )
    conversation.last_message_at = sent_at
    await session.commit()

    # Push a WS event so any assignee currently viewing the thread sees
    # the AI's reply live — without this, the operator has to switch
    # tabs (which force-reloads the detail) before the outbound bubble
    # appears. Same shape as ``conversations/service.py::receive_webhook``
    # uses for inbound events so the frontend's ``onIncomingNotification``
    # matches on ``payload.conversation_id`` uniformly. Best-effort:
    # ``notify`` never raises, and no assignee → skip silently (the
    # conversation is still human-unowned; no one to push to).
    if conversation.assigned_to_id is not None:
        from src.app.core.notifications.service import notify

        await notify(
            org_id=conversation.org_id,
            user_id=conversation.assigned_to_id,
            type="conversation.message",
            title=f"AI replied on {conversation.channel.value}",
            body=text[:160] or None,
            payload={
                "conversation_id": str(conversation.id),
                "channel": conversation.channel.value,
                "author": "ai",
            },
        )


async def route_email_inbound(
    session: AsyncSession,
    *,
    conversation: Conversation,
    inbound_email: email_guardrails.InboundEmail | None = None,
    inbound_text: str | None = None,  # noqa: ARG001 — legacy signature; kept for API stability
) -> None:
    """Email counterpart to :func:`route_whatsapp_inbound`. Runs the
    reply-worthiness guardrail (:mod:`~core.ai_assistants.email_guardrails`)
    before ever considering an AI reply, so newsletters / bounces /
    role-account mail never trigger the LLM.

    Gate order:

      1. ``config.AI_EMAIL_INBOUND_ENABLED`` false → silent return.
         Orgs upgrading without a bound email assistant see zero
         behaviour change until ops flip the flag.
      2. ``conversation.ai_paused`` → silent return (human owns thread).
      3. ``inbound_email is None`` (legacy caller w/o envelope) →
         fail-closed silent return.
      4. Guardrail rejects → structured log line records the reason
         for post-hoc analytics; no reply fires.
      5. No assistant bound to the ``email`` channel for this org →
         silent skip.
      6. Otherwise → :func:`_run_ai_email_reply` composes the reply
         via the shared LLM runtime + dispatches through
         :func:`~core.conversations.adapters.email.send_email` (SMTP
         or OAuth, resolved via
         :func:`~core.shared.email.org_sender.resolve_org_sender`).

    ``inbound_email`` is the guardrail input built by the caller from
    the raw MIME envelope: ``sender_email`` from ``From:``, ``headers``
    from every mail header, ``body_text`` from the plain-text
    alternative. Mailgun's ingest task (:mod:`~core.email.mailgun.tasks`)
    populates it before invoking us via
    :func:`~core.conversations.adapters.email._persist_inbound_email`.
    The old ``inbound_text``-only signature stays accepted for API
    stability but fails closed (no headers ⇒ no way to filter role
    mail safely).
    """
    from config import AI_EMAIL_INBOUND_ENABLED

    if not AI_EMAIL_INBOUND_ENABLED:
        return None

    await session.refresh(conversation)
    if conversation.ai_paused:
        return None

    if inbound_email is None:
        # Legacy call site — no envelope, no guardrail possible. Refuse
        # to auto-reply from an under-informed context (fail-closed).
        logger.info(
            "ai_dispatch.email skipped conv=%s reason=no_envelope",
            conversation.id,
        )
        return None

    ok, skip_reason = email_guardrails.is_reply_worthy(inbound_email)
    if not ok:
        logger.info(
            "ai_dispatch.email skipped conv=%s reason=%s sender=%s",
            conversation.id,
            skip_reason,
            inbound_email.sender_email,
        )
        return None

    # Resolve the org's email-bound assistant. Unlike WhatsApp, email
    # has no legacy per-conversation ``ai_handling`` flag — a bound
    # assistant is the only route to an auto-reply.
    bound = await _da.find_active_assistant_bound_to_channel(
        session,
        channel=AiAssistantChannel.email.value,
    )
    if bound is None:
        logger.info(
            "ai_dispatch.email skipped conv=%s reason=no_bound_assistant",
            conversation.id,
        )
        return None

    try:
        await _run_ai_email_reply(
            session,
            conversation=conversation,
            assistant_id=bound.id,
            inbound_email=inbound_email,
        )
    except Exception:  # pragma: no cover — defensive
        logger.exception(
            "ai_dispatch.email failed conv=%s assistant=%s",
            conversation.id,
            bound.id,
        )
    return None


async def _run_ai_email_reply(
    session: AsyncSession,
    *,
    conversation: Conversation,
    assistant_id: uuid.UUID,
    inbound_email: email_guardrails.InboundEmail,
) -> None:
    """Generate + send an AI reply on an inbound email conversation.

    Mirrors the shape of :func:`run_whatsapp_ai_turn` but routes
    the outbound through
    :func:`core.conversations.adapters.email.send_email` (which owns
    the SMTP / OAuth dispatch fork + compliance + tracking machinery)
    with ``sender_user_id=None`` + ``ai_assistant_id=<uuid>`` so the
    persisted row carries ``payload.author='ai'`` for the frontend
    + reporting queries.

    Threading headers derive from the inbound envelope directly
    (RFC-5322 ``Message-ID`` + ``References``) rather than a stored
    parent Message row — the guardrail input carries these already
    and re-querying the DB would just add a round-trip.

    Silent-skip cases (return None without raising):

      * ``conversation.contact_id`` is None — Mailgun path can create
        bare conversations for unknown senders. We won't auto-reply
        to an unresolved identity.
      * :func:`core.ai_assistants.runtime.reply_once` yielded empty
        text (stop-keyword / budget-cap / empty-KB fallback).
      * :func:`core.shared.email.org_sender.resolve_org_sender`
        returns None — org has no verified SMTP sender AND no live
        OAuth mailbox.
      * Contact is ``email_opt_out=True`` — send_email raises
        ``OptedOut``; caught here since AI replies must respect
        opt-out.
      * Org has no physical address configured — ``MissingCompanyAddress``
        caught here (CAN-SPAM); logged so ops sees the gap.
    """
    from src.app.core.ai_assistants import email_threading
    from src.app.core.ai_assistants.runtime import reply_once
    from src.app.core.conversations.adapters.email import (
        MissingCompanyAddress,
        OptedOut,
        send_email,
    )
    from src.app.shared.email.org_sender import (
        OrgOauthBackend,
        OrgSmtpBackend,
        resolve_org_sender,
    )

    if conversation.contact_id is None:
        logger.info(
            "ai_dispatch.email skipped conv=%s reason=no_contact",
            conversation.id,
        )
        return None

    # 1. Generate the reply text via the shared runtime. ``reply_once``
    #    mints its own runtime-side "widget"-shape conversation
    #    (session_token ``email:<uuid>``) so ChatRuntime's own message
    #    persistence never collides with the inbox conversation's
    #    Message rows. Same isolation pattern chatbots use.
    #    ``is_public=True`` matches the WhatsApp inbound reply — treats
    #    the external sender as untrusted so the active-status gate +
    #    output sanitiser both fire (URL / email allow-list, PII strip).
    reply_text = await reply_once(
        db=session,
        org_id=conversation.org_id,
        assistant_id=assistant_id,
        user_message=inbound_email.body_text,
        session_token=f"email:{conversation.id}",
        is_public=True,
    )
    if not reply_text:
        logger.info(
            "ai_dispatch.email skipped conv=%s reason=empty_reply",
            conversation.id,
        )
        return None

    # 2. Compose the reply envelope (Re: subject, quoted body,
    #    In-Reply-To, References chain). Header values from the
    #    inbound guardrail envelope — lower-cased for case-insensitive
    #    RFC-5322 lookup. The bare Message-ID (no angle brackets) is
    #    what threading helpers + send_email consume; MIME builder
    #    re-brackets on the way out.
    hdrs_lower = {k.lower(): v for k, v in (inbound_email.headers or {}).items()}
    inbound_msg_id = hdrs_lower.get("message-id")
    if inbound_msg_id:
        inbound_msg_id = inbound_msg_id.strip().lstrip("<").rstrip(">")
    inbound_refs = hdrs_lower.get("references")
    thread = email_threading.build_reply_thread(
        ai_reply_text=reply_text,
        inbound_subject=inbound_email.subject,
        inbound_message_id=inbound_msg_id,
        inbound_references=inbound_refs,
        inbound_body_text=inbound_email.body_text,
    )

    # 3. Resolve which backend to send from. ``resolve_org_sender``
    #    returns an ``OrgSmtpBackend`` (verified SMTP sender — the
    #    Mailgun path) OR ``OrgOauthBackend`` (live Gmail / Microsoft
    #    mailbox) OR None. Only two of the three concrete types exist;
    #    fall through unconditionally when None.
    backend = await resolve_org_sender(session, org_id=conversation.org_id)
    if backend is None:
        logger.info(
            "ai_dispatch.email skipped conv=%s reason=no_org_sender",
            conversation.id,
        )
        return None

    account_id: uuid.UUID | None = None
    smtp_sender_id: uuid.UUID | None = None
    if isinstance(backend, OrgSmtpBackend):
        smtp_sender_id = backend.sender.id
    elif isinstance(backend, OrgOauthBackend):
        account_id = backend.account.id

    # 4. Dispatch through send_email — reuses opt-out, CAN-SPAM,
    #    tracking, tokenised open/click/unsubscribe links, activities
    #    + audit. Threading headers come in via the explicit-raw
    #    params so send_email doesn't re-query for a parent Message.
    try:
        await send_email(
            session,
            org_id=conversation.org_id,
            sender_user_id=None,
            ai_assistant_id=assistant_id,
            account_id=account_id,
            smtp_sender_id=smtp_sender_id,
            contact_id=conversation.contact_id,
            subject=thread.subject,
            body_text=thread.body,
            body_html=None,
            in_reply_to_raw=thread.in_reply_to,
            references_chain_raw=thread.references,
            conversation_id=conversation.id,
        )
    except OptedOut:
        logger.info(
            "ai_dispatch.email skipped conv=%s reason=contact_opted_out",
            conversation.id,
        )
        return None
    except MissingCompanyAddress:
        logger.warning(
            "ai_dispatch.email skipped conv=%s reason=org_missing_address",
            conversation.id,
        )
        return None

    logger.info(
        "ai_dispatch.email sent conv=%s assistant=%s sender=%s",
        conversation.id,
        assistant_id,
        inbound_email.sender_email,
    )


__all__ = ["route_email_inbound", "route_whatsapp_inbound", "run_whatsapp_ai_turn"]
