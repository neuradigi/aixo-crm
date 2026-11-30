"""templates-page-refresh Step 8 — the Sync Status button's service
(``sync_service.sync_org_with_meta``) and the hourly refresh.

The full sync itself is covered in ``tests/test_whatsapp_templates.py``;
here it is stubbed so the lock / cooldown / failure rules are what's
under test. Each test uses a fresh org id, so the shared cooldown store
never carries state between tests.
"""

from __future__ import annotations

import uuid

import pytest

from src.app.core.conversations.adapters.whatsapp import WhatsAppNotConnected
from src.app.core.integrations.whatsapp.exceptions import MetaUnavailable
from src.app.core.templates import sync_service
from src.app.shared.rate_limit_shared import acquire_cooldown, release_cooldown

pytestmark = pytest.mark.asyncio

_FULL_SYNC_COUNTS = {
    "added": 1,
    "updated": 4,
    "removed": 0,
    "total": 5,
    "status_changed": 2,
    "quality_changed": 3,
    "imported": 1,
    "cleared": 0,
}


@pytest.fixture
def full_sync(monkeypatch):
    calls: list[uuid.UUID | None] = []
    outcome: dict[str, object] = {"raise": None}

    async def _sync_templates(_session, *, actor_id=None):
        calls.append(actor_id)
        if outcome["raise"] is not None:
            raise outcome["raise"]
        return dict(_FULL_SYNC_COUNTS)

    monkeypatch.setattr(sync_service, "sync_templates", _sync_templates)
    return calls, outcome


async def _run(org_id: uuid.UUID):
    return await sync_service.sync_org_with_meta(object(), org_id=org_id, actor_id=None)


async def test_a_run_returns_the_button_counts(full_sync):
    counts = await _run(uuid.uuid4())
    assert counts == {
        "checked": 5,
        "status_changed": 2,
        "quality_changed": 3,
        "imported": 1,
        "cleared": 0,
    }


async def test_a_second_click_right_after_success_is_throttled(full_sync):
    org_id = uuid.uuid4()
    await _run(org_id)
    with pytest.raises(sync_service.SyncThrottled) as exc_info:
        await _run(org_id)
    assert exc_info.value.running is False
    assert 1 <= exc_info.value.retry_after_seconds <= 30
    assert len(full_sync[0]) == 1


async def test_a_click_while_a_run_holds_the_lock_is_throttled(full_sync):
    org_id = uuid.uuid4()
    lock_key = f"templates:sync-run:{org_id}"
    assert await acquire_cooldown(lock_key, 60)
    try:
        with pytest.raises(sync_service.SyncThrottled) as exc_info:
            await _run(org_id)
    finally:
        await release_cooldown(lock_key)
    assert exc_info.value.running is True
    assert full_sync[0] == []


@pytest.mark.parametrize("error", [MetaUnavailable("down"), WhatsAppNotConnected("nope")])
async def test_a_failed_run_releases_the_lock_and_leaves_no_cooldown(full_sync, error):
    calls, outcome = full_sync
    org_id = uuid.uuid4()
    outcome["raise"] = error
    with pytest.raises(type(error)):
        await _run(org_id)

    outcome["raise"] = None
    await _run(org_id)
    assert len(calls) == 2


async def test_hourly_refresh_visits_connected_orgs_and_survives_a_failure(monkeypatch):
    good, bad = uuid.uuid4(), uuid.uuid4()
    visited: list[uuid.UUID] = []

    async def _org_ids(_session):
        return [bad, good]

    async def _refresh(_session, *, org_id):
        visited.append(org_id)
        if org_id == bad:
            raise MetaUnavailable("down")
        return {"checked": 4, "status_changed": 1, "quality_changed": 2}

    monkeypatch.setattr(sync_service.wa_da, "list_connected_org_ids", _org_ids)
    monkeypatch.setattr(sync_service, "refresh_org_from_meta", _refresh)

    totals = await sync_service.refresh_all_orgs_from_meta()

    assert visited == [bad, good]
    assert totals == {
        "orgs": 2,
        "checked": 4,
        "status_changed": 1,
        "quality_changed": 2,
        "failed": 1,
    }
