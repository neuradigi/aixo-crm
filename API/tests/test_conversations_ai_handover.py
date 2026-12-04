"""AI → team handover + takeover side-effects in the conversations
service.

Pins the behaviours behind the "AI kept replying after Take over" and
"AI promised a call but nobody was told" reports:

  * Take over (``pause_ai``) and every won auto-pause cancel parked
    chatbot runs, so a bot's *Assign AI Assistant* node stops answering.
  * ``hand_over_to_team`` pauses AI, runs assignment, and notifies the
    assignee — or everyone who can assign conversations when nobody is
    assigned.

Mock-based: the DB-live pause/resume semantics are covered by
``test_conversations_ai_pause.py``.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from src.app.core.conversations.models import ConversationChannel

_SVC = "src.app.core.conversations.service"
_CANCEL = "src.app.core.chatbots.engine.cancel_parked_runs_for_conversation"


def _fake_conv(**overrides) -> SimpleNamespace:  # type: ignore[no-untyped-def]
    base = {
        "id": uuid.uuid4(),
        "org_id": uuid.uuid4(),
        "channel": ConversationChannel.whatsapp,
        "assigned_to_id": None,
        "ai_paused": False,
        "last_message_at": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


# --- parked bot runs are cancelled on every kind of pause ----------------


async def test_pause_ai_cancels_parked_bot_runs() -> None:
    from src.app.core.conversations import service

    conv = _fake_conv()
    with (
        patch(f"{_SVC}.get_conversation", new=AsyncMock(return_value=conv)),
        patch(f"{_SVC}._snapshot", new=MagicMock(return_value={})),
        patch(f"{_SVC}._display_name_for", new=AsyncMock(return_value="Mohammed")),
        patch(f"{_SVC}._insert_takeover_system_message", new=MagicMock()),
        patch(f"{_SVC}._da.pause_conversation_ai_cas", new=AsyncMock(return_value=True)),
        patch("src.app.core.audit.log", new=AsyncMock()),
        patch(_CANCEL, new=AsyncMock(return_value=1)) as cancel_mock,
    ):
        await service.pause_ai(AsyncMock(), conversation_id=conv.id, actor_user_id=uuid.uuid4())
    cancel_mock.assert_awaited_once()
    assert cancel_mock.call_args.kwargs["conversation_id"] == conv.id
    assert cancel_mock.call_args.kwargs["reason"] == "human_took_over"


async def test_auto_pause_for_ai_handover_cancels_runs_and_marks_thread() -> None:
    from src.app.core.conversations import service

    conv = _fake_conv()
    insert_mock = MagicMock()
    with (
        patch(f"{_SVC}._da.pause_conversation_ai_cas", new=AsyncMock(return_value=True)),
        patch(f"{_SVC}._da.insert_message", new=insert_mock),
        patch(_CANCEL, new=AsyncMock(return_value=1)) as cancel_mock,
    ):
        won = await service.apply_auto_pause(
            AsyncMock(), conversation=conv, actor_user_id=None, reason="ai_handover"
        )
    assert won is True
    marker = insert_mock.call_args.args[1]
    assert "AI handed this conversation to the team" in marker.text
    assert cancel_mock.call_args.kwargs["reason"] == "handed_to_human"


async def test_auto_pause_lost_cas_leaves_runs_alone() -> None:
    from src.app.core.conversations import service

    with (
        patch(f"{_SVC}._da.pause_conversation_ai_cas", new=AsyncMock(return_value=False)),
        patch(_CANCEL, new=AsyncMock()) as cancel_mock,
    ):
        won = await service.apply_auto_pause(
            AsyncMock(), conversation=_fake_conv(), actor_user_id=None, reason="ai_handover"
        )
    assert won is False
    cancel_mock.assert_not_called()


# --- hand_over_to_team ----------------------------------------------------


async def _hand_over(conv, *, paused: bool = True, admins=None):  # type: ignore[no-untyped-def]
    from src.app.core.conversations import service

    with (
        patch(f"{_SVC}.apply_auto_pause", new=AsyncMock(return_value=paused)) as pause_mock,
        patch(
            "src.app.core.integrations.whatsapp.assignment_engine.dispatch_assignment",
            new=AsyncMock(return_value=None),
        ) as assign_mock,
        patch(
            "src.app.core.permissions.data_access.list_user_ids_with_permission",
            new=AsyncMock(return_value=admins or []),
        ) as perms_mock,
        patch(f"{_SVC}.notify", new=AsyncMock()) as notify_mock,
        patch("src.app.core.audit.log", new=AsyncMock()),
    ):
        result = await service.hand_over_to_team(
            AsyncMock(),
            conversation=conv,
            reason="handover_keyword",
            customer_text="Mujhe call karo",
        )
    return result, pause_mock, assign_mock, perms_mock, notify_mock


async def test_hand_over_notifies_assignee() -> None:
    assignee = uuid.uuid4()
    conv = _fake_conv(assigned_to_id=assignee)
    result, pause_mock, assign_mock, perms_mock, notify_mock = await _hand_over(conv)
    assert result is True
    assert pause_mock.call_args.kwargs["reason"] == "handover_keyword"
    assign_mock.assert_not_called()
    perms_mock.assert_not_called()
    notify_mock.assert_awaited_once()
    kwargs = notify_mock.call_args.kwargs
    assert kwargs["user_id"] == assignee
    assert kwargs["body"] == "Mujhe call karo"
    assert kwargs["payload"]["conversation_id"] == str(conv.id)


async def test_hand_over_unassigned_runs_assignment_then_notifies_assigners() -> None:
    """No assignment rule picked anyone → everyone who can assign
    conversations hears about it, so the request never sits unseen."""
    admins = [uuid.uuid4(), uuid.uuid4()]
    conv = _fake_conv()
    result, _pause, assign_mock, perms_mock, notify_mock = await _hand_over(conv, admins=admins)
    assert result is True
    assign_mock.assert_awaited_once()
    assert perms_mock.call_args.kwargs["permission_key"] == "conversations.assign_others"
    assert [c.kwargs["user_id"] for c in notify_mock.call_args_list] == admins


async def test_hand_over_when_already_paused_is_a_no_op() -> None:
    result, _pause, assign_mock, _perms, notify_mock = await _hand_over(_fake_conv(), paused=False)
    assert result is False
    assign_mock.assert_not_called()
    notify_mock.assert_not_called()
