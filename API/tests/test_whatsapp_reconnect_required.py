"""A WhatsApp token Meta rejects at send time flips the connection to
"Reconnect required" and tells everyone who can reconnect it — once."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from src.app.core import audit
from src.app.core.conversations.adapters.whatsapp import WhatsAppAdapter, WhatsAppAuthError
from src.app.core.integrations import data_access as integrations_da
from src.app.core.integrations import service as integrations_service
from src.app.core.integrations.models import IntegrationStatus
from src.app.core.notifications import service as notifications_service
from src.app.core.permissions import data_access as permissions_da
from src.app.shared import db as shared_db


class _FakeSession:
    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def commit(self) -> None:
        return None


@pytest.fixture
def connection(monkeypatch) -> dict[str, Any]:
    """One connected WhatsApp integration with two people who can manage
    integrations; records the bells sent."""
    row = SimpleNamespace(status=IntegrationStatus.connected, last_error=None)
    admins = [uuid.uuid4(), uuid.uuid4()]
    bells: list[dict[str, Any]] = []

    async def _get_integration(_session, _integration_id):
        return row

    async def _managers(_session, *, org_id, permission_key):
        assert permission_key == "settings.integrations.manage"
        return admins

    async def _notify(**kwargs):
        bells.append(kwargs)

    async def _audit(*_a, **_k):
        return None

    monkeypatch.setattr(shared_db, "async_session", lambda: _FakeSession())
    monkeypatch.setattr(integrations_da, "get_integration_by_id", _get_integration)
    monkeypatch.setattr(permissions_da, "list_user_ids_with_permission", _managers)
    monkeypatch.setattr(notifications_service, "notify", _notify)
    monkeypatch.setattr(audit, "log", _audit)
    return {"row": row, "admins": admins, "bells": bells}


async def _reject(integration_id: uuid.UUID) -> None:
    await integrations_service.mark_credentials_rejected(
        org_id=uuid.uuid4(),
        integration_id=integration_id,
        provider_label="WhatsApp",
        reason="send rejected: 401 Error validating access token (code 190)",
    )


@pytest.mark.asyncio
async def test_rejected_token_flips_to_reconnect_required_and_bells_managers(connection):
    await _reject(uuid.uuid4())

    assert connection["row"].status == IntegrationStatus.error
    assert "190" in connection["row"].last_error
    assert [b["user_id"] for b in connection["bells"]] == connection["admins"]
    assert {b["type"] for b in connection["bells"]} == {"integration.reconnect_required"}
    assert connection["bells"][0]["title"] == "WhatsApp needs reconnecting"


@pytest.mark.asyncio
async def test_only_the_first_rejection_rings(connection):
    """A campaign hitting a dead token on every row sends one bell each."""
    integration_id = uuid.uuid4()
    await _reject(integration_id)
    await _reject(integration_id)

    assert len(connection["bells"]) == len(connection["admins"])


class _Rejecting:
    """httpx stand-in: Meta's answer to an expired token."""

    async def __aenter__(self) -> _Rejecting:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def post(self, *_a, **_k):
        body = '{"error": {"message": "Error validating access token", "code": 190}}'
        return SimpleNamespace(
            status_code=401,
            text=body,
            json=lambda: {"error": {"message": "Error validating access token", "code": 190}},
            headers={},
        )


@pytest.mark.asyncio
async def test_send_with_rejected_token_flags_its_connection(monkeypatch):
    flagged: list[uuid.UUID] = []

    async def _mark(*, org_id, integration_id, provider_label, reason):
        flagged.append(integration_id)

    monkeypatch.setattr(integrations_service, "mark_credentials_rejected", _mark)
    integration_id = uuid.uuid4()
    adapter = WhatsAppAdapter(
        phone_id="PHONE123",
        token="expired",
        app_secret="s",
        verify_token="v",
        http_client_factory=_Rejecting,
        org_id=uuid.uuid4(),
        integration_id=integration_id,
    )

    with pytest.raises(WhatsAppAuthError):
        await adapter.send(
            org_id=uuid.uuid4(), external_id="+919876500000", text="hi", attachments=[]
        )
    assert flagged == [integration_id]
