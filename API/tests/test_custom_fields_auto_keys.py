"""Custom fields are created from a label alone (`tasks/auto-keys/` step 1).

The server derives `field_key`, keeps labels unique per org + entity
(built-in fields included), and applies the same rule on rename.
"""

from __future__ import annotations

import uuid

import pytest

from src.app.core.custom_fields.models import CustomFieldDefinition, FieldSource, FieldType
from src.app.core.tenants.models import Organization
from tests.test_custom_fields_crud import _grant_custom_fields, _login

_URL = "/api/v1/custom-fields"


async def _headers(client, seeded_admin) -> dict[str, str]:
    await _grant_custom_fields(seeded_admin["role"].id, "custom_fields.read", "custom_fields.write")
    token = await _login(
        client,
        org_slug=seeded_admin["org"].slug,
        email=seeded_admin["user"].email,
        password=seeded_admin["password"],
    )
    return {"Authorization": f"Bearer {token}"}


async def _insert_field(org_id: uuid.UUID, *, field_key: str, field_label: str) -> uuid.UUID:
    from tests.conftest import TestSession

    field = CustomFieldDefinition(
        id=uuid.uuid4(),
        org_id=org_id,
        entity_type="contact",
        field_key=field_key,
        field_label=field_label,
        field_type=FieldType.text,
        source=FieldSource.user,
    )
    async with TestSession() as session:
        session.add(field)
        await session.commit()
    return field.id


def _field(label: str, entity_type: str = "contact") -> dict[str, str]:
    return {"entity_type": entity_type, "field_label": label, "field_type": "text"}


@pytest.mark.asyncio
async def test_create_derives_key_and_stores_normalized_label(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)

    resp = await layered_client.post(_URL, json=_field("  Visa   expiry "), headers=headers)

    assert resp.status_code == 201, resp.text
    assert resp.json()["field_key"] == "visa_expiry"
    assert resp.json()["field_label"] == "Visa expiry"


@pytest.mark.asyncio
async def test_a_sent_field_key_is_ignored(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)

    resp = await layered_client.post(
        _URL, json={**_field("Passport number"), "field_key": "chosen_key"}, headers=headers
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["field_key"] == "passport_number"


@pytest.mark.asyncio
async def test_duplicate_label_conflicts_on_same_entity_only(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)
    first = await layered_client.post(_URL, json=_field("Visa expiry"), headers=headers)
    assert first.status_code == 201, first.text

    for variant in ("VISA EXPIRY", "Visa  expiry", "Visa ex​piry"):
        dup = await layered_client.post(_URL, json=_field(variant), headers=headers)
        assert dup.status_code == 409, (variant, dup.text)
        assert "already exists" in dup.json()["message"]

    on_lead = await layered_client.post(_URL, json=_field("Visa expiry", "lead"), headers=headers)
    assert on_lead.status_code == 201, on_lead.text
    assert on_lead.json()["field_key"] == "visa_expiry"


@pytest.mark.asyncio
async def test_built_in_label_conflicts_but_a_variant_is_allowed(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)

    clash = await layered_client.post(_URL, json=_field("email"), headers=headers)
    assert clash.status_code == 409, clash.text
    assert "built-in" in clash.json()["message"]
    assert "Alternate email" in clash.json()["message"]

    variant = await layered_client.post(_URL, json=_field("Alternate email"), headers=headers)
    assert variant.status_code == 201, variant.text
    assert variant.json()["field_key"] == "alternate_email"


@pytest.mark.asyncio
async def test_different_label_with_same_key_base_gets_a_suffix(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)
    await layered_client.post(_URL, json=_field("Visa expiry"), headers=headers)

    resp = await layered_client.post(_URL, json=_field("Visa-expiry"), headers=headers)

    assert resp.status_code == 201, resp.text
    assert resp.json()["field_key"] == "visa_expiry_2"


@pytest.mark.asyncio
async def test_label_with_nothing_visible_is_rejected(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)

    resp = await layered_client.post(_URL, json=_field("​‎"), headers=headers)

    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_rename_rule_and_key_immutability(layered_client, seeded_admin):
    org_id = seeded_admin["org"].id
    headers = await _headers(layered_client, seeded_admin)
    # Two legacy rows that already share a label.
    notes_id = await _insert_field(org_id, field_key="notes", field_label="Notes")
    await _insert_field(org_id, field_key="notes_2", field_label="Notes")
    budget = await layered_client.post(_URL, json=_field("Budget"), headers=headers)
    assert budget.status_code == 201, budget.text

    # The edit form re-sends the unchanged label: never blocked.
    resave = await layered_client.patch(
        f"{_URL}/{notes_id}",
        json={"field_label": "Notes", "is_required": True, "is_hidden": False},
        headers=headers,
    )
    assert resave.status_code == 200, resave.text

    clash = await layered_client.patch(
        f"{_URL}/{notes_id}", json={"field_label": "budget"}, headers=headers
    )
    assert clash.status_code == 409, clash.text

    renamed = await layered_client.patch(
        f"{_URL}/{notes_id}",
        json={"field_label": "Meeting notes", "field_key": "meeting_notes"},
        headers=headers,
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["field_label"] == "Meeting notes"
    assert renamed.json()["field_key"] == "notes"


@pytest.mark.asyncio
async def test_another_orgs_fields_do_not_affect_the_key(layered_client, seeded_admin):
    from tests.conftest import TestSession

    other_org_id = uuid.uuid4()
    async with TestSession() as session:
        session.add(
            Organization(id=other_org_id, name="Other", slug=f"other-{other_org_id.hex[:6]}")
        )
        await session.commit()
    await _insert_field(other_org_id, field_key="visa_expiry", field_label="Visa expiry")
    headers = await _headers(layered_client, seeded_admin)

    resp = await layered_client.post(_URL, json=_field("Visa expiry"), headers=headers)

    assert resp.status_code == 201, resp.text
    assert resp.json()["field_key"] == "visa_expiry"
