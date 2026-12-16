"""A click / open / unsubscribe on a campaign email finds the campaign
row it was sent for, however the row keyed the send — so the campaign
report counts it. A Gmail send is keyed by Gmail's message id, which the
email keeps as ``payload.provider_message_id`` (its own
``channel_message_id`` is the RFC Message-ID)."""

from __future__ import annotations

import uuid

import pytest

from src.app.core.campaigns import data_access as campaigns_da
from src.app.core.campaigns.models import Campaign, CampaignMessage, CampaignMessageStatus
from src.app.core.contacts.models import Contact
from src.app.core.conversations.models import (
    Conversation,
    ConversationChannel,
    Message,
    MessageDirection,
)
from src.app.core.tenants.models import Organization


async def _campaign_send(test_db, *, row_key: str | None, provider_id: str | None):
    """One email campaign send: the sent email and its campaign row,
    keyed by ``row_key`` (None = keyed by the email's own id)."""
    org = Organization(id=uuid.uuid4(), name="Tracking", slug=f"t-{uuid.uuid4().hex[:8]}")
    test_db.add(org)
    await test_db.flush()
    contact = Contact(org_id=org.id, full_name="Batch Test", email="batch@example.com")
    test_db.add(contact)
    await test_db.flush()
    conversation = Conversation(
        org_id=org.id,
        channel=ConversationChannel.email,
        external_id="batch@example.com",
        contact_id=contact.id,
    )
    test_db.add(conversation)
    await test_db.flush()
    message = Message(
        id=uuid.uuid4(),
        org_id=org.id,
        conversation_id=conversation.id,
        direction=MessageDirection.out,
        text="Hi",
        channel_message_id=f"{uuid.uuid4().hex}@crm.example",
        payload={"provider": "gmail", "provider_message_id": provider_id},
    )
    campaign = Campaign(org_id=org.id, name="Diwali", channel=ConversationChannel.email)
    test_db.add_all([message, campaign])
    await test_db.flush()
    row = CampaignMessage(
        org_id=org.id,
        campaign_id=campaign.id,
        contact_id=contact.id,
        channel_message_id=row_key or str(message.id),
        status=CampaignMessageStatus.sent,
    )
    test_db.add(row)
    await test_db.commit()
    return message, row


@pytest.mark.asyncio
async def test_gmail_send_is_found_by_gmails_message_id(test_db):
    message, row = await _campaign_send(
        test_db, row_key="1a27e7563379669e", provider_id="1a27e7563379669e"
    )
    found = await campaigns_da.get_campaign_message_for_email(test_db, message_id=message.id)
    assert found is not None and found.id == row.id


@pytest.mark.asyncio
async def test_send_without_a_provider_id_is_found_by_our_message_id(test_db):
    message, row = await _campaign_send(test_db, row_key=None, provider_id=None)
    found = await campaigns_da.get_campaign_message_for_email(test_db, message_id=message.id)
    assert found is not None and found.id == row.id
