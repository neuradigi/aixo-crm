"""`GET /api/v1/leads?tag=…` (lead-tag-nurture Step 4) — filter the leads
list by the person's tags — plus the toolbar Remarks filter, which the
list now actually applies.
"""

from __future__ import annotations

import uuid

import pytest

from src.app.core.contacts.models import Contact
from src.app.shared.context import RequestContext, reset_context, set_context
from tests.test_leads_log_update import _create_lead, _grant, _login, _seed_pipeline_and_contact


async def _add_contact(org_id: uuid.UUID, name: str, tags: list[str]) -> uuid.UUID:
    from tests.conftest import TestSession

    token = set_context(RequestContext(org_id=org_id))
    try:
        async with TestSession() as session:
            contact = Contact(org_id=org_id, full_name=name, custom_data={}, tags=tags)
            session.add(contact)
            await session.commit()
            return contact.id
    finally:
        reset_context(token)


async def _setup(client, seeded_admin):
    org = seeded_admin["org"]
    await _grant(seeded_admin["role"].id, "leads.read", "leads.write", "leads.export")
    untagged = await _seed_pipeline_and_contact(org.id)
    token = await _login(
        client,
        org_slug=org.slug,
        email=seeded_admin["user"].email,
        password=seeded_admin["password"],
    )
    headers = {"Authorization": f"Bearer {token}"}
    leads = {"untagged": await _create_lead(client, headers, untagged)}
    for name, tags in (
        ("web", ["Website Development"]),
        ("video", ["Video Editing", "VIP"]),
        ("seo", ["SEO Services"]),
    ):
        contact_id = await _add_contact(org.id, name, tags)
        leads[name] = await _create_lead(client, headers, contact_id)
    return leads, headers


@pytest.mark.asyncio
async def test_tag_filter_returns_leads_whose_contact_has_any_tag(layered_client, seeded_admin):
    leads, headers = await _setup(layered_client, seeded_admin)
    resp = await layered_client.get(
        "/api/v1/leads",
        params=[("tag", "Website Development"), ("tag", "VIP")],
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert {item["id"] for item in resp.json()["items"]} == {leads["web"], leads["video"]}


@pytest.mark.asyncio
async def test_export_applies_the_tag_filter(layered_client, seeded_admin):
    _leads, headers = await _setup(layered_client, seeded_admin)
    resp = await layered_client.get(
        "/api/v1/leads/export.csv", params={"tag": "SEO Services"}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    rows = [line for line in resp.text.splitlines() if line.strip()]
    assert len(rows) == 2  # header + the one SEO lead


@pytest.mark.asyncio
async def test_more_than_20_tag_filters_is_422(layered_client, seeded_admin):
    _leads, headers = await _setup(layered_client, seeded_admin)
    resp = await layered_client.get(
        "/api/v1/leads", params=[("tag", f"t{i}") for i in range(21)], headers=headers
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_remarks_filter_matches_note_text(layered_client, seeded_admin):
    leads, headers = await _setup(layered_client, seeded_admin)
    logged = await layered_client.post(
        f"/api/v1/leads/{leads['web']}/log-update",
        json={"if_current_stage": "new", "remarks": "Wants a sofa demo"},
        headers=headers,
    )
    assert logged.status_code == 200, logged.text

    hit = await layered_client.get(
        "/api/v1/leads", params={"remarks_contains": "sofa"}, headers=headers
    )
    miss = await layered_client.get(
        "/api/v1/leads", params={"remarks_contains": "chair"}, headers=headers
    )
    assert [item["id"] for item in hit.json()["items"]] == [leads["web"]]
    assert miss.json()["items"] == []
