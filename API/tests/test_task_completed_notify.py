"""Who hears that a task was completed: its creator and its assignee,
never the person who marked it done."""

from __future__ import annotations

import uuid

import pytest

from src.app.core.notifications import service as notifications_service
from src.app.core.tasks import service as tasks_service
from src.app.core.tasks.models import Task, TaskPriority, TaskStatus


def _task(*, creator: uuid.UUID | None, assignee: uuid.UUID) -> Task:
    return Task(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        title="Call back about the 2BHK",
        assigned_to_id=assignee,
        created_by_id=creator,
        priority=TaskPriority.med,
        status=TaskStatus.done,
    )


@pytest.fixture
def notified(monkeypatch) -> list[uuid.UUID]:
    recipients: list[uuid.UUID] = []

    async def _notify(**kwargs):
        recipients.append(kwargs["user_id"])

    monkeypatch.setattr(notifications_service, "notify", _notify)
    return recipients


async def _complete(task: Task, *, actor: uuid.UUID | None) -> None:
    await tasks_service._notify_task_event(
        org_id=task.org_id, task=task, event_type="task.completed", actor_user_id=actor
    )


@pytest.mark.asyncio
async def test_assignee_completes_owner_task_only_owner_hears(notified):
    owner, employee = uuid.uuid4(), uuid.uuid4()
    await _complete(_task(creator=owner, assignee=employee), actor=employee)
    assert notified == [owner]


@pytest.mark.asyncio
async def test_creator_completes_delegated_task_assignee_hears(notified):
    owner, employee = uuid.uuid4(), uuid.uuid4()
    await _complete(_task(creator=owner, assignee=employee), actor=owner)
    assert notified == [employee]


@pytest.mark.asyncio
async def test_own_task_completed_by_self_tells_nobody(notified):
    rep = uuid.uuid4()
    await _complete(_task(creator=rep, assignee=rep), actor=rep)
    assert notified == []


@pytest.mark.asyncio
async def test_workflow_task_closed_by_the_system_tells_the_assignee(notified):
    rep = uuid.uuid4()
    await _complete(_task(creator=None, assignee=rep), actor=None)
    assert notified == [rep]
