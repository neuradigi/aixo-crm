"""WhatsApp webhook intake — full HTTP round-trip through the router.

The router-level test exercises:
  - GET handshake (`hub.mode=subscribe`) returns the challenge when the
    verify token matches an org's stored WhatsApp config.
  - POST routing by `metadata.phone_number_id` to that org's config, then
    signature verification against its app secret (bad → 403, good → 202).
  - parse_webhook → engine → DB: a conversation + an inbound message
    are persisted, and the contact is auto-resolved (a placeholder
    contact is created when none matches the phone).
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
import pytest_asyncio
from sqlalchemy import select

import config
from src.app.core.contacts.models import Contact
from src.app.core.conversations.models import (
    Conversation,
    ConversationChannel,
    Message,
)
from src.app.core.conversations.service import UNKNOWN_WHATSAPP_CONTACT_NAME
from src.app.core.integrations.crypto import encrypt
from src.app.core.integrations.models import (
    Integration,
    IntegrationProvider,
    IntegrationStatus,
)
from src.app.core.integrations.whatsapp.models import WhatsAppAccountConfig

APP_SECRET = "wa-test-secret"
VERIFY_TOKEN = "wa-verify-tok"
PHONE_ID = "100200300400500"


@pytest_asyncio.fixture
async def wa_org(seeded_admin, monkeypatch):
    """Connect WhatsApp for the seeded org: one integration + one config
    holding the phone id, verify token and (encrypted) app secret the
    tests sign with. The platform-level secret is blanked so the per-org
    secret is the one checked, whatever the container's env holds."""
    from tests.conftest import TestSession

    monkeypatch.setattr(config, "WHATSAPP_APP_SECRET", "")
    org = seeded_admin["org"]
    async with TestSession() as session:
        integration = Integration(
            org_id=org.id,
            provider=IntegrationProvider.whatsapp,
            account_id=PHONE_ID,
            access_token_enc=encrypt("T"),
            status=IntegrationStatus.connected,
        )
        session.add(integration)
        await session.flush()
        session.add(
            WhatsAppAccountConfig(
                org_id=org.id,
                integration_id=integration.id,
                phone_id=PHONE_ID,
                waba_id="900800700600500",
                display_phone_number="+91 98765 00000",
                app_secret_enc=encrypt(APP_SECRET),
                verify_token=VERIFY_TOKEN,
                api_version="v19.0",
            )
        )
        await session.commit()
    return org


def _sign(body: bytes) -> str:
    digest = hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _sample_envelope(
    sender_phone: str = "919876500000",
    text: str = "Hi from a customer",
    wamid: str = "wamid.HBgL12345",
) -> dict:
    return {
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": PHONE_ID},
                            "messages": [
                                {
                                    "from": sender_phone,
                                    "id": wamid,
                                    "timestamp": "1700000000",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ]
            }
        ]
    }


async def _post(client, body: bytes, signature: str):
    return await client.post(
        "/api/v1/conversations/webhooks/whatsapp",
        content=body,
        headers={"Content-Type": "application/json", "x-hub-signature-256": signature},
    )


@pytest.mark.asyncio
async def test_verify_handshake_returns_challenge(layered_client, wa_org):
    resp = await layered_client.get(
        "/api/v1/conversations/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": VERIFY_TOKEN,
            "hub.challenge": "42",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.text == "42"


@pytest.mark.asyncio
async def test_verify_handshake_wrong_token_returns_403(layered_client, wa_org):
    resp = await layered_client.get(
        "/api/v1/conversations/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong",
            "hub.challenge": "42",
        },
    )
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_webhook_rejects_invalid_signature(layered_client, wa_org):
    body = json.dumps(_sample_envelope()).encode()
    resp = await _post(layered_client, body, "sha256=deadbeef")
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_webhook_persists_message_and_creates_contact(layered_client, wa_org):
    body = json.dumps(_sample_envelope()).encode()
    resp = await _post(layered_client, body, _sign(body))
    assert resp.status_code == 202, resp.text

    from tests.conftest import TestSession

    async with TestSession() as session:
        convs = (await session.execute(select(Conversation))).scalars().all()
        assert len(convs) == 1
        conv = convs[0]
        assert conv.org_id == wa_org.id
        assert conv.channel == ConversationChannel.whatsapp
        assert conv.external_id == "+919876500000"
        assert conv.unread_count == 1
        assert conv.contact_id is not None

        msgs = (await session.execute(select(Message))).scalars().all()
        assert len(msgs) == 1
        assert msgs[0].text == "Hi from a customer"
        assert msgs[0].channel_message_id == "wamid.HBgL12345"

        # Auto-created placeholder contact (the payload carries no profile name).
        contact = (
            await session.execute(select(Contact).where(Contact.id == conv.contact_id))
        ).scalar_one()
        assert contact.phone == "+919876500000"
        assert contact.full_name == UNKNOWN_WHATSAPP_CONTACT_NAME
        assert contact.source == "whatsapp"


@pytest.mark.asyncio
async def test_webhook_existing_contact_reused(layered_client, wa_org):
    """If a contact with the matching phone already exists, link to
    it instead of creating a duplicate placeholder."""
    from tests.conftest import TestSession

    async with TestSession() as session:
        c = Contact(
            org_id=wa_org.id,
            full_name="Rakesh Kumar",
            phone="+919876500000",
        )
        session.add(c)
        await session.commit()
        await session.refresh(c)
        existing_id = c.id

    body = json.dumps(_sample_envelope()).encode()
    resp = await _post(layered_client, body, _sign(body))
    assert resp.status_code == 202, resp.text

    async with TestSession() as session:
        conv = (await session.execute(select(Conversation))).scalar_one()
        assert conv.contact_id == existing_id
        # No duplicate contact got minted.
        contacts = (await session.execute(select(Contact))).scalars().all()
        assert len(contacts) == 1


@pytest.mark.asyncio
async def test_webhook_unparseable_envelope_returns_400(layered_client, wa_org):
    body = json.dumps({"hello": "world"}).encode()
    resp = await _post(layered_client, body, _sign(body))
    assert resp.status_code == 400, resp.text
