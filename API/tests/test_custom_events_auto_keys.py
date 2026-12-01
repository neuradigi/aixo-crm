"""Custom events are created from a name alone (`tasks/auto-keys/` step 4).

The server derives `event_key` (never a reserved prefix, never a key a
live or deleted event holds), keeps live names unique, and lists the
human label of a date-scheduled event's field.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.app.core.custom_events import service as events_service
from src.app.core.custom_events.models import CustomEvent
from src.app.core.custom_fields.models import CustomFieldDefinition, FieldSource, FieldType
from src.app.core.permissions.models import RolePermission
from src.app.core.permissions.service import register_permission
from src.app.core.tenants.models import Organization
from tests.test_custom_fields_crud import _login

_URL = "/api/v1/custom-events"
_SCHEDULE = {"offset_days": 0, "recurring": "none", "hour_local": 9}


async def _headers(client, seeded_admin) -> dict[str, str]:
    from tests.conftest import TestSession

    async with TestSession() as session:
        for key in (
            "custom_events.read",
            "custom_events.manage",
            "custom_fields.read",
            "custom_fields.write",
        ):
            perm = await register_permission(
                session, key=key, module=key.split(".")[0], description=key
            )
            await session.execute(
                pg_insert(RolePermission)
                .values(role_id=seeded_admin["role"].id, permission_id=perm.id)
                .on_conflict_do_nothing(index_elements=["role_id", "permission_id"])
            )
        await session.commit()
    token = await _login(
        client,
        org_slug=seeded_admin["org"].slug,
        email=seeded_admin["user"].email,
        password=seeded_admin["password"],
    )
    return {"Authorization": f"Bearer {token}"}


async def _create(client, headers, name: str, **extra) -> dict:
    resp = await client.post(_URL, json={"name": name, **extra}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_create_derives_key_and_ignores_a_sent_key(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)

    plain = await _create(layered_client, headers, "  Visa   expired ")
    sent = await _create(layered_client, headers, "Passport renewed", event_key="chosen_key")

    assert plain["event_key"] == "visa_expired"
    assert plain["name"] == "Visa expired"
    assert sent["event_key"] == "passport_renewed"


@pytest.mark.asyncio
async def test_reserved_prefixes_get_event_in_front(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)

    assert (await _create(layered_client, headers, "Lead lost"))["event_key"] == "event_lead_lost"
    assert (await _create(layered_client, headers, "Lead"))["event_key"] == "event_lead"


@pytest.mark.asyncio
async def test_a_deleted_events_key_is_never_reused(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)
    first = await _create(layered_client, headers, "Visa expired")
    deleted = await layered_client.delete(f"{_URL}/{first['id']}", headers=headers)
    assert deleted.status_code == 204, deleted.text

    again = await _create(layered_client, headers, "Visa expired")

    assert first["event_key"] == "visa_expired"
    assert again["event_key"] == "visa_expired_2"


@pytest.mark.asyncio
async def test_live_names_are_unique(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)
    await _create(layered_client, headers, "Visa expired")

    for variant in ("VISA EXPIRED", "Visa  expired", "Visa ex​pired"):
        dup = await layered_client.post(_URL, json={"name": variant}, headers=headers)
        assert dup.status_code == 409, (variant, dup.text)
        assert "already exists" in dup.json()["message"]


@pytest.mark.asyncio
async def test_rename_rule(layered_client, seeded_admin):
    headers = await _headers(layered_client, seeded_admin)
    await _create(layered_client, headers, "Visa expired")
    other = await _create(layered_client, headers, "Passport renewed")

    clash = await layered_client.put(
        f"{_URL}/{other['id']}", json={"name": "visa expired"}, headers=headers
    )
    assert clash.status_code == 409, clash.text

    recase = await layered_client.put(
        f"{_URL}/{other['id']}", json={"name": "PASSPORT renewed"}, headers=headers
    )
    assert recase.status_code == 200, recase.text
    assert recase.json()["name"] == "PASSPORT renewed"
    assert recase.json()["event_key"] == "passport_renewed"


@pytest.mark.asyncio
async def test_two_orgs_get_the_same_key(layered_client, seeded_admin):
    from tests.conftest import TestSession

    other_org_id = uuid.uuid4()
    async with TestSession() as session:
        session.add(
            Organization(id=other_org_id, name="Other", slug=f"other-{other_org_id.hex[:6]}")
        )
        await session.flush()
        session.add(CustomEvent(org_id=other_org_id, event_key="visa_expired", name="Visa expired"))
        await session.commit()
    headers = await _headers(layered_client, seeded_admin)

    created = await _create(layered_client, headers, "Visa expired")

    assert created["event_key"] == "visa_expired"


@pytest.mark.asyncio
async def test_workflow_picker_description_uses_the_name(layered_client, seeded_admin):
    from tests.conftest import TestSession

    headers = await _headers(layered_client, seeded_admin)
    await _create(layered_client, headers, "Visa expired")

    async with TestSession() as session:
        entries = await events_service.list_for_workflow_picker(
            session, org_id=seeded_admin["org"].id
        )

    assert entries[0]["description"] == 'Fires when staff logs "Visa expired" on a contact.'


@pytest.mark.asyncio
async def test_list_shows_the_schedule_fields_label(layered_client, seeded_admin):
    from tests.conftest import TestSession

    org_id = seeded_admin["org"].id
    headers = await _headers(layered_client, seeded_admin)
    field_id = uuid.uuid4()
    async with TestSession() as session:
        session.add(
            CustomFieldDefinition(
                id=field_id,
                org_id=org_id,
                entity_type="contact",
                field_key="visa_expiry_date",
                field_label="Visa expiry date",
                field_type=FieldType.date,
                source=FieldSource.user,
            )
        )
        await session.commit()
    await _create(
        layered_client,
        headers,
        "Visa reminder",
        schedule_type="date_field",
        schedule={**_SCHEDULE, "source": "custom", "field_ref": "visa_expiry_date"},
    )
    await _create(
        layered_client,
        headers,
        "Birthday",
        schedule_type="date_field",
        schedule={**_SCHEDULE, "source": "system", "field_ref": "date_of_birth"},
    )
    await _create(layered_client, headers, "Manual one")

    async def labels() -> dict[str, str | None]:
        resp = await layered_client.get(_URL, headers=headers)
        assert resp.status_code == 200, resp.text
        return {item["name"]: item["schedule_field_label"] for item in resp.json()}

    assert await labels() == {
        "Visa reminder": "Visa expiry date",
        "Birthday": "Date of birth",
        "Manual one": None,
    }

    # Hidden fields still resolve.
    async with TestSession() as session:
        await session.execute(
            update(CustomFieldDefinition)
            .where(CustomFieldDefinition.id == field_id)
            .values(is_hidden=True)
        )
        await session.commit()
    assert (await labels())["Visa reminder"] == "Visa expiry date"

    deleted = await layered_client.delete(f"/api/v1/custom-fields/{field_id}", headers=headers)
    assert deleted.status_code == 204, deleted.text
    assert (await labels())["Visa reminder"] == "Deleted field"
