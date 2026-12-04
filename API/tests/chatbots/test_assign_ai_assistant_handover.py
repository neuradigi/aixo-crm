"""*Assign AI Assistant* node — takeover + handover exits.

Pins the fix for "AI kept replying after a human took over": a parked
run woken on a conversation whose AI is paused ends without calling
the AI, and a turn that hands the chat to the team ends the run.
WhatsApp turns go through the shared ``run_whatsapp_ai_turn`` so the
node gets thread history + handover like a bound assistant does.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from src.app.core.chatbots.nodes import assign_ai_assistant
from src.app.core.conversations.models import ConversationChannel

_NODE = "src.app.core.chatbots.nodes.assign_ai_assistant"


def _resume_ctx() -> SimpleNamespace:
    conv_id = uuid.uuid4()
    return SimpleNamespace(
        session=AsyncMock(),
        run=SimpleNamespace(id=uuid.uuid4(), org_id=uuid.uuid4(), conversation_id=conv_id),
        node_config={},
        run_context={
            "resumed_from_park": True,
            "ai_assistant_id": str(uuid.uuid4()),
            "ai_assistant_max_turns": 0,
            "ai_assistant_turns_remaining": 0,
            "last_inbound_text": "Mujhe call karo",
        },
        is_test=False,
    )


def _conv(*, ai_paused: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        channel=ConversationChannel.whatsapp,
        ai_paused=ai_paused,
        assigned_to_id=None,
    )


async def _resume(conv: SimpleNamespace, *, handed_over: bool = False):  # type: ignore[no-untyped-def]
    with (
        patch(f"{_NODE}._shared.load_conversation", new=AsyncMock(return_value=conv)),
        patch(f"{_NODE}._run_ai_turn_and_send", new=AsyncMock(return_value=handed_over)) as turn,
    ):
        result = await assign_ai_assistant.handle(_resume_ctx())
    return result, turn


async def test_resume_on_paused_conversation_ends_run_without_ai() -> None:
    result, turn = await _resume(_conv(ai_paused=True))
    turn.assert_not_called()
    assert result.end_run is True
    assert result.output["reason"] == "ai_paused"
    assert result.context_patch["ai_assistant_id"] is None


async def test_resume_that_hands_over_ends_run() -> None:
    result, turn = await _resume(_conv(), handed_over=True)
    turn.assert_awaited_once()
    assert result.end_run is True
    assert result.output["reason"] == "handed_to_human"


async def test_resume_without_handover_parks_for_next_inbound() -> None:
    result, _turn = await _resume(_conv())
    assert result.end_run is False
    assert result.park_key is not None
    assert result.park_key[0] == "reply"


async def test_whatsapp_turn_uses_shared_dispatch_path() -> None:
    conv = _conv()
    assistant_id = uuid.uuid4()
    with patch(
        "src.app.core.ai_assistants.dispatch.run_whatsapp_ai_turn",
        new=AsyncMock(return_value=True),
    ) as shared_turn:
        handed = await assign_ai_assistant._run_ai_turn_and_send(
            AsyncMock(), conversation=conv, assistant_id=assistant_id, user_text="Mumbai"
        )
    assert handed is True
    kwargs = shared_turn.call_args.kwargs
    assert kwargs["conversation"] is conv
    assert kwargs["assistant_id"] == assistant_id
    assert kwargs["inbound_text"] == "Mumbai"
    assert kwargs["source"] == "chatbot_ai_assistant_node"
