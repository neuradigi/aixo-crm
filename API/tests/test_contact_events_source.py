"""``contact.created`` / ``contact.updated`` publish for a contact with a
source. ``Contact.source`` is free text; the publishers read
``.value`` on it, so every contact with a source (manual, widget, Meta…)
crashed the publish and workflows on these triggers never ran.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from src.app.core.contacts import service as contacts_service
from src.app.core.events import bus

pytestmark = pytest.mark.asyncio


class _Session:
    async def execute(self, *_a, **_k):
        return SimpleNamespace(scalar_one_or_none=lambda: None)


def _contact():
    return SimpleNamespace(
        id=uuid.uuid4(),
        full_name="Rahul",
        email="rahul@example.com",
        phone="+919876543210",
        source="meta_ads",
        tags=["VIP"],
        custom_data={},
        updated_at=None,
    )


@pytest.fixture
def published(monkeypatch):
    events: list[tuple[str, dict]] = []

    async def _publish(event_type, payload, **_kwargs):
        events.append((event_type, payload))

    monkeypatch.setattr(bus, "publish", _publish)
    return events


async def test_contact_created_publishes_with_a_text_source(published):
    await contacts_service._publish_contact_created(
        session=_Session(), org_id=uuid.uuid4(), contact=_contact()
    )
    [(event_type, payload)] = published
    assert event_type == "contact.created"
    assert payload["source"] == "meta_ads"
    assert payload["contact"]["source"] == "meta_ads"


async def test_contact_updated_publishes_with_a_text_source(published):
    await contacts_service._publish_contact_updated(
        session=_Session(),
        org_id=uuid.uuid4(),
        contact=_contact(),
        changed_fields=["tags"],
        org_payload={"id": "o", "name": "Org", "slug": "org"},
    )
    [(event_type, payload)] = published
    assert event_type == "contact.updated"
    assert payload["contact"]["source"] == "meta_ads"
