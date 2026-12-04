"""lead-tag-nurture Step 6 — the workflow WhatsApp step.

* An invalid number is skipped before anything is sent.
* A send to the run's own contact goes through their conversation, so a
  message row exists for Meta's delivered / read / failed statuses, and
  the step records the message id.
* A send to anyone else (lead owner, typed-in number) keeps the direct path.
* Meta's ``failed`` status lands on the message; run history reads it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.app.core.conversations import service as conversations_service
from src.app.core.conversations.exceptions import TemplateSendRejected
from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.actions import send as send_module

pytestmark = pytest.mark.asyncio

_PHONE = "+91 98765 43210"


def test_whatsapp_number_check():
    assert send_module._is_whatsapp_number("+91 98765 43210")
    assert not send_module._is_whatsapp_number("12")
    assert not send_module._is_whatsapp_number("+1234567890123456")


@pytest.fixture
def step(monkeypatch):
    """Patch everything before the send so each test sets the recipient
    and watches which send path ran."""
    template = SimpleNamespace(id=uuid.uuid4(), body_text="Hi", subject=None, channel="whatsapp")
    seen: dict = {}

    async def _template(*_a, **_k):
        return template, None

    async def _no_dup(*_a, **_k):
        return False

    async def _no_gate(*_a, **_k):
        return None

    async def _start(_session, *, channel, contact_id):
        seen["conversation_for"] = contact_id
        return SimpleNamespace(id=uuid.uuid4())

    async def _send(_session, **kwargs):
        seen["template_send"] = kwargs
        return SimpleNamespace(id=uuid.uuid4(), channel_message_id="wamid.1", text="Hi Ravi")

    direct = AsyncMock(return_value=(SimpleNamespace(channel_message_id="wamid.2"), "Hi"))
    monkeypatch.setattr(send_module, "_sendable_template", _template)
    monkeypatch.setattr(send_module, "_already_sent_today", _no_dup)
    monkeypatch.setattr(send_module, "_gate_or_skip", _no_gate)
    monkeypatch.setattr(conversations_service, "start_conversation", _start)
    monkeypatch.setattr(conversations_service, "send_template_message", _send)
    monkeypatch.setattr(send_module, "_send_whatsapp_cloud_template", direct)
    monkeypatch.setattr(
        "src.app.core.conversations.adapters.whatsapp.resolve_whatsapp_adapter",
        AsyncMock(return_value=object()),
    )
    monkeypatch.setattr(
        "src.app.core.tenants.data_access.get_organization_by_id",
        AsyncMock(
            return_value=SimpleNamespace(
                name="Neuradigi", support_email="", timezone="Asia/Kolkata"
            )
        ),
    )
    seen["direct"] = direct
    seen["template"] = template
    return seen


def _recipient(monkeypatch, value: str) -> None:
    async def _resolve(*_a, **_k):
        return value, None

    monkeypatch.setattr(send_module, "_resolve_recipient_or_skip", _resolve)


async def _run_step(contact_phone: str = _PHONE, *, variables=None, fallbacks=None, context=None):
    run = SimpleNamespace(id=uuid.uuid4(), org_id=uuid.uuid4(), workflow_id=uuid.uuid4())
    run.contact_id = uuid.uuid4()
    step_run = SimpleNamespace(id=uuid.uuid4(), payload={"template_id": "t"})
    config = {
        "recipient": "contact.phone",
        "variables": variables or {},
        "fallbacks": fallbacks or {},
    }
    node = {"id": "wa1", "type": "send.whatsapp", "config": config}
    context = {**(context or {}), "contact": {"phone": contact_phone, "first_name": "Ravi"}}
    result = await send_module._send_whatsapp(
        object(), run=run, step_run=step_run, node=node, context=context
    )
    return run, step_run, result


async def test_invalid_number_is_skipped_before_sending(step, monkeypatch):
    _recipient(monkeypatch, "12")
    _run, _step_run, result = await _run_step()
    assert result.skip_reason == "invalid_phone"
    assert "template_send" not in step


async def test_contact_send_goes_through_their_conversation(step, monkeypatch):
    _recipient(monkeypatch, "+919876543210")
    run, step_run, result = await _run_step()
    assert result.skip_reason is None
    assert step["conversation_for"] == run.contact_id
    sent = step["template_send"]
    assert sent["user_id"] is None
    assert sent["extra_payload"]["author"] == "workflow"
    assert sent["extra_payload"]["workflow_run_id"] == str(run.id)
    assert step_run.payload["message_id"] == result.output["message_id"]
    assert step_run.payload["template_id"] == "t"
    step["direct"].assert_not_awaited()


async def test_send_to_another_number_keeps_the_direct_path(step, monkeypatch):
    _recipient(monkeypatch, "+14155550123")  # e.g. the lead owner
    _run, step_run, result = await _run_step()
    assert result.output["channel_message_id"] == "wamid.2"
    assert "template_send" not in step
    assert "message_id" not in step_run.payload


async def test_numbered_slots_are_filled_from_the_steps_map(step, monkeypatch):
    _recipient(monkeypatch, "+919876543210")
    step["template"].body_text = "Hi {{1}}, see you {{2}} at {{3}} ({{4}}, {{5}})"
    variables = {
        "1": "{{contact.first_name}}",
        "2": "on {{appointment.date}}",
        "3": "{{appointment.time}}",
        "4": "{{appointment.location}}",
        "5": "{{appointment.title}}",
    }
    appointment = {"scheduled_at": "2026-12-05T05:00:00+00:00"}  # 10:30 in Kolkata
    await _run_step(
        variables=variables, fallbacks={"4": "our showroom"}, context={"appointment": appointment}
    )
    assert step["template_send"]["variables"] == {
        "1": "Ravi",
        "2": "on Sat, 5 Dec 2026",
        "3": "10:30 AM",
        "4": "our showroom",
        "5": "Customer",
    }


async def test_the_lead_owner_is_looked_up_when_a_value_uses_them(step, monkeypatch):
    _recipient(monkeypatch, "+919876543210")
    step["template"].body_text = "{{1}} will call you"
    owner = SimpleNamespace(full_name="Priya Sharma", phone="+919000000001")
    lookup = AsyncMock(return_value=owner)
    monkeypatch.setattr("src.app.core.users.service.get_user_by_uuid", lookup)
    lead = {"assigned_to_id": str(uuid.uuid4())}
    await _run_step(
        variables={"1": "{{lead.owner_name}} ({{lead.owner_phone}})"}, context={"lead": lead}
    )
    assert step["template_send"]["variables"] == {"1": "Priya Sharma (+919000000001)"}
    await _run_step(variables={"1": "{{contact.first_name}}"}, context={"lead": lead})
    lookup.assert_awaited_once()


async def test_named_variables_are_filled_from_the_runs_data(step, monkeypatch):
    _recipient(monkeypatch, "+14155550123")  # the direct path fills the same way
    step["template"].body_text = "Your lead is {{lead.status}} with {{org.name}}"
    await _run_step(context={"lead": {"status": "new"}})
    assert step["direct"].await_args.kwargs["values"] == {1: "new", 2: "Neuradigi"}


async def test_template_send_refusal_is_a_skip(step, monkeypatch):
    _recipient(monkeypatch, "+919876543210")

    async def _blocked(_session, **_k):
        raise TemplateSendRejected("blocked", "on the block list")

    monkeypatch.setattr(conversations_service, "send_template_message", _blocked)
    _run, _step_run, result = await _run_step()
    assert result.skip_reason == "blocked"


# --- delivery status ------------------------------------------------------


class _Session:
    async def commit(self):
        return None

    async def refresh(self, _row):
        return None


def _message(**fields):
    base = {
        "id": uuid.uuid4(),
        "conversation_id": uuid.uuid4(),
        "delivered_at": None,
        "read_at": None,
        "failed_at": None,
        "failure_reason": None,
    }
    return SimpleNamespace(**{**base, **fields})


async def test_failed_status_is_recorded_and_kept(monkeypatch):
    row = _message()

    async def _lookup(*_a, **_k):
        return row

    monkeypatch.setattr(conversations_service._da, "get_message_by_channel_id_org_scoped", _lookup)
    when = datetime.now(UTC)
    await conversations_service.apply_channel_status_to_message(
        _Session(),
        channel_message_id="wamid.1",
        meta_status="failed",
        timestamp=when,
        error="Message undeliverable",
    )
    assert row.failed_at == when
    assert row.failure_reason == "Message undeliverable"

    await conversations_service.apply_channel_status_to_message(
        _Session(), channel_message_id="wamid.1", meta_status="delivered", timestamp=when
    )
    assert row.failed_at == when


async def test_run_history_reports_each_step_message_status(monkeypatch):
    now = datetime.now(UTC)
    failed = _message(failed_at=now, failure_reason="Not on WhatsApp")
    read = _message(delivered_at=now, read_at=now)

    async def _list(_session, *, org_id, message_ids):
        assert set(message_ids) == {failed.id, read.id}
        return [failed, read]

    monkeypatch.setattr("src.app.core.conversations.data_access.list_messages_by_ids", _list)
    steps = [
        SimpleNamespace(payload={"message_id": str(failed.id)}),
        SimpleNamespace(payload={"message_id": str(read.id)}),
        SimpleNamespace(payload={"template_id": "t"}),
    ]
    out = await workflows_service._step_messages(object(), org_id=uuid.uuid4(), step_runs=steps)
    assert out[str(failed.id)] == {"status": "failed", "failure_reason": "Not on WhatsApp"}
    assert out[str(read.id)]["status"] == "read"
