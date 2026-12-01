"""A deleted custom field's key is never handed out again
(`tasks/auto-keys/` step 2)."""

from __future__ import annotations

import uuid

import pytest

from src.app.core.custom_fields.models import (
    CustomFieldDefinition,
    CustomFieldRetiredKey,
    FieldSource,
    FieldType,
)
from src.app.core.tenants.models import Organization
from tests.test_custom_fields_auto_keys import _field, _headers

_URL = "/api/v1/custom-fields"


async def _create(client, headers, label: str, entity_type: str = "contact") -> dict:
    resp = await client.post(_URL, json=_field(label, entity_type), headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_recreating_a_deleted_field_gets_a_new_key(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)
    first = await _create(layered_client, headers, "Visa expiry")
    deleted = await layered_client.delete(f"{_URL}/{first['id']}", headers=headers)
    assert deleted.status_code == 204, deleted.text

    again = await _create(layered_client, headers, "Visa expiry")

    assert first["field_key"] == "visa_expiry"
    assert again["field_key"] == "visa_expiry_2"


@pytest.mark.asyncio
async def test_a_key_retired_on_one_entity_is_free_on_another(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)
    on_lead = await _create(layered_client, headers, "Visa expiry", "lead")
    await layered_client.delete(f"{_URL}/{on_lead['id']}", headers=headers)

    on_contact = await _create(layered_client, headers, "Visa expiry", "contact")

    assert on_contact["field_key"] == "visa_expiry"


@pytest.mark.asyncio
async def test_another_orgs_retired_key_does_not_affect_this_org(layered_client, seeded_admin):
    from tests.conftest import TestSession

    other_org_id = uuid.uuid4()
    async with TestSession() as session:
        session.add(
            Organization(id=other_org_id, name="Other", slug=f"other-{other_org_id.hex[:6]}")
        )
        await session.flush()
        session.add(
            CustomFieldRetiredKey(
                org_id=other_org_id, entity_type="contact", field_key="visa_expiry"
            )
        )
        await session.commit()
    headers = await _headers(layered_client, seeded_admin)

    created = await _create(layered_client, headers, "Visa expiry")

    assert created["field_key"] == "visa_expiry"


@pytest.mark.asyncio
async def test_deleting_a_key_that_is_already_retired_succeeds(layered_client, seeded_admin):
    """A pack can re-create a retired key with an explicit `field_key`;
    deleting that field again must not trip the retired-key unique index."""
    from tests.conftest import TestSession

    org_id = seeded_admin["org"].id
    field_id = uuid.uuid4()
    async with TestSession() as session:
        session.add(
            CustomFieldRetiredKey(org_id=org_id, entity_type="contact", field_key="wood_grade")
        )
        session.add(
            CustomFieldDefinition(
                id=field_id,
                org_id=org_id,
                entity_type="contact",
                field_key="wood_grade",
                field_label="Wood grade",
                field_type=FieldType.text,
                source=FieldSource.pack,
                pack_id="furniture",
            )
        )
        await session.commit()
    headers = await _headers(layered_client, seeded_admin)

    resp = await layered_client.delete(f"{_URL}/{field_id}", headers=headers)

    assert resp.status_code == 204, resp.text
