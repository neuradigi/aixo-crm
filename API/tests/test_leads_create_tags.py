"""`POST /api/v1/leads` with `contact_tags` (lead-tag-nurture Step 3).

Tags picked on the New lead form land on the contact in the same commit
as the lead, before `lead.created` fires; the event carries them as
`lead_tags` so workflows can start on them.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.app.core.contacts import service as contacts_service
from src.app.core.events import bus
from tests.test_leads_log_update import _grant, _login, _seed_pipeline_and_contact
from tests.test_leads_log_update_tags import _contact_tags


@pytest.fixture
def published(monkeypatch):
    """Capture tag events, `lead.created` payloads and lead tag events
    instead of publishing."""
    events: dict[str, list[Any]] = {"tags": [], "lead_created": [], "lead_tag": []}

    async def _tag(*, session, org_id, contact, event_type, tag, org_payload=None):
        events["tags"].append((event_type, tag))

    async def _updated(*, session, org_id, contact, changed_fields, org_payload=None):
        return None

    async def _publish(event_type, payload, **_kwargs):
        if event_type == "lead.created":
            events["lead_created"].append(payload)
        if event_type in ("lead.tagged", "lead.untagged"):
            events["lead_tag"].append((event_type, payload["lead_id"], payload["tag"]))

    monkeypatch.setattr(contacts_service, "_publish_contact_tag_event", _tag)
    monkeypatch.setattr(contacts_service, "_publish_contact_updated", _updated)
    monkeypatch.setattr(bus, "publish", _publish)
    return events


async def _setup(client, seeded_admin, *keys: str):
    org = seeded_admin["org"]
    await _grant(seeded_admin["role"].id, "leads.read", "leads.write", *keys)
    contact_id = await _seed_pipeline_and_contact(org.id)
    token = await _login(
        client,
        org_slug=org.slug,
        email=seeded_admin["user"].email,
        password=seeded_admin["password"],
    )
    return contact_id, {"Authorization": f"Bearer {token}"}


async def _create(client, headers, contact_id, tags):
    return await client.post(
        "/api/v1/leads",
        json={"contact_id": str(contact_id), "pipeline_stage": "new", "contact_tags": tags},
        headers=headers,
    )


@pytest.mark.asyncio
async def test_tags_land_on_contact_and_in_lead_created(layered_client, seeded_admin, published):
    contact_id, headers = await _setup(layered_client, seeded_admin, "contacts.write")
    resp = await _create(layered_client, headers, contact_id, ["Website Development", "VIP"])
    assert resp.status_code == 201, resp.text
    assert resp.json()["ingest_action"] == "created"

    tags = ["Website Development", "VIP"]
    assert await _contact_tags(seeded_admin["org"].id, contact_id) == tags
    assert published["tags"] == [("contact.tag_added", t) for t in tags]
    payload = published["lead_created"][0]
    assert payload["lead_tags"] == tags
    assert payload["contact"]["tags"] == tags


@pytest.mark.asyncio
async def test_tag_the_person_already_has_still_counts_for_the_lead(
    layered_client, seeded_admin, published
):
    contact_id, headers = await _setup(layered_client, seeded_admin, "contacts.write")
    first = await _create(layered_client, headers, contact_id, ["Video Editing"])
    assert first.status_code == 201, first.text
    # Close the first enquiry so the second creates its own lead.
    closed = await layered_client.post(
        f"/api/v1/leads/{first.json()['id']}/move-stage", json={"to_stage": "won"}, headers=headers
    )
    assert closed.status_code == 200, closed.text
    published["tags"].clear()

    second = await _create(layered_client, headers, contact_id, ["Website Development"])
    assert second.status_code == 201, second.text
    assert second.json()["ingest_action"] == "created"
    payload = published["lead_created"][-1]
    # Only this enquiry's tag — not the person's earlier Video Editing tag.
    assert payload["lead_tags"] == ["Website Development"]
    assert set(payload["contact"]["tags"]) == {"Video Editing", "Website Development"}


@pytest.mark.asyncio
async def test_lead_without_tags_has_empty_lead_tags(layered_client, seeded_admin, published):
    contact_id, headers = await _setup(layered_client, seeded_admin)
    resp = await _create(layered_client, headers, contact_id, None)
    assert resp.status_code == 201, resp.text
    assert published["lead_created"][0]["lead_tags"] == []
    assert published["tags"] == []


@pytest.mark.asyncio
async def test_merge_into_open_lead_still_tags_the_contact(layered_client, seeded_admin, published):
    contact_id, headers = await _setup(layered_client, seeded_admin, "contacts.write")
    first = await _create(layered_client, headers, contact_id, None)
    assert first.status_code == 201, first.text

    merged = await _create(layered_client, headers, contact_id, ["SEO Services"])
    assert merged.status_code == 201, merged.text
    assert merged.json()["ingest_action"] == "merged"
    assert await _contact_tags(seeded_admin["org"].id, contact_id) == ["SEO Services"]
    assert published["tags"] == [("contact.tag_added", "SEO Services")]


@pytest.mark.asyncio
async def test_tags_without_contacts_write_are_403(layered_client, seeded_admin, published):
    contact_id, headers = await _setup(layered_client, seeded_admin)
    resp = await _create(layered_client, headers, contact_id, ["VIP"])
    assert resp.status_code == 403, resp.text
    assert await _contact_tags(seeded_admin["org"].id, contact_id) == []
    assert published["lead_created"] == []


@pytest.mark.asyncio
async def test_more_than_32_tags_is_422_and_writes_nothing(layered_client, seeded_admin, published):
    contact_id, headers = await _setup(layered_client, seeded_admin, "contacts.write")
    resp = await _create(layered_client, headers, contact_id, [f"t{i}" for i in range(33)])
    assert resp.status_code == 422, resp.text
    assert await _contact_tags(seeded_admin["org"].id, contact_id) == []
    assert published["lead_created"] == []


# --- lead.tagged / lead.untagged (Step 5) ---------------------------------


@pytest.mark.asyncio
async def test_each_tag_given_with_a_new_lead_fires_lead_tagged_once(
    layered_client, seeded_admin, published
):
    contact_id, headers = await _setup(layered_client, seeded_admin, "contacts.write")
    resp = await _create(layered_client, headers, contact_id, ["Website Development", "VIP"])
    lead_id = resp.json()["id"]
    assert published["lead_tag"] == [
        ("lead.tagged", lead_id, "Website Development"),
        ("lead.tagged", lead_id, "VIP"),
    ]


@pytest.mark.asyncio
async def test_tagging_the_person_tags_their_open_lead_only(
    layered_client, seeded_admin, published
):
    contact_id, headers = await _setup(layered_client, seeded_admin, "contacts.write")
    lead_id = (await _create(layered_client, headers, contact_id, None)).json()["id"]

    added = await layered_client.post(
        f"/api/v1/contacts/{contact_id}/tags", json={"add": ["SEO Services"]}, headers=headers
    )
    assert added.status_code == 200, added.text
    removed = await layered_client.post(
        f"/api/v1/contacts/{contact_id}/tags", json={"remove": ["SEO Services"]}, headers=headers
    )
    assert removed.status_code == 200, removed.text
    assert published["lead_tag"] == [
        ("lead.tagged", lead_id, "SEO Services"),
        ("lead.untagged", lead_id, "SEO Services"),
    ]

    won = await layered_client.post(
        f"/api/v1/leads/{lead_id}/move-stage", json={"to_stage": "won"}, headers=headers
    )
    assert won.status_code == 200, won.text
    published["lead_tag"].clear()
    await layered_client.post(
        f"/api/v1/contacts/{contact_id}/tags", json={"add": ["Upsell"]}, headers=headers
    )
    assert published["lead_tag"] == []
