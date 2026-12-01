"""Conversations are only ever assigned to active staff of their own org
(`tasks/whatsapp-assignment-scope/` step 1).

Every path that hands a conversation to someone other than the
signed-in caller goes through `conversations.service.eligible_assignees`
with the CONVERSATION's org: WhatsApp assignment rules (all
strategies), keyword `assign_to_user`, chatbot hand-off and manual
`PATCH`.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import text as sql_text

from src.app.core.chatbots.nodes.handoff_to_human import handle as handoff_handle
from src.app.core.conversations.models import (
    Conversation,
    ConversationChannel,
    ConversationTag,
    ConversationTagAssignment,
)
from src.app.core.integrations.whatsapp import assignment_engine
from src.app.core.integrations.whatsapp.keyword_engine import _action_assign_to_user
from src.app.core.integrations.whatsapp.models import (
    AssignmentStrategy,
    WhatsAppAssignmentRule,
)
from src.app.core.permissions.models import Role
from src.app.core.tenants.models import Organization
from src.app.core.users import data_access as users_da
from src.app.core.users.models import OrganizationMember
from src.models.user import UserInfo as LegacyUserInfo
from src.models.user import UserLogin
from tests.test_conversations_crud import _grant, _login


async def _make_org() -> tuple[uuid.UUID, uuid.UUID]:
    """A fresh org plus a role its members hold. Returns (org_id, role_id)."""
    from tests.conftest import TestSession

    org_id, role_id = uuid.uuid4(), uuid.uuid4()
    async with TestSession() as session:
        session.add(Organization(id=org_id, name="Org", slug=f"org-{org_id.hex[:8]}"))
        await session.flush()
        session.add(Role(id=role_id, org_id=org_id, name="agent", is_system=False))
        await session.commit()
    return org_id, role_id


async def _make_member(
    org_id: uuid.UUID,
    role_id: uuid.UUID,
    *,
    member_active: bool = True,
    login_active: bool = True,
) -> uuid.UUID:
    """A user with one membership in ``org_id``. Returns its legacy UUID."""
    from src.app.shared.security.password import hash_password
    from tests.conftest import TestSession

    user_uuid = uuid.uuid4()
    login = UserLogin(
        user_id=f"u-{user_uuid.hex[:10]}",
        password=hash_password("Admin@123"),
        is_active=login_active,
    )
    async with TestSession() as session:
        session.add(login)
        await session.flush()
        await session.execute(
            sql_text("UPDATE tbl_user_login SET legacy_uuid = :uuid WHERE id = :id"),
            {"uuid": str(user_uuid), "id": login.id},
        )
        await session.execute(
            sql_text("INSERT INTO users (id) VALUES (:uuid) ON CONFLICT DO NOTHING"),
            {"uuid": str(user_uuid)},
        )
        session.add(
            LegacyUserInfo(
                member_id=login.id,
                first_name="Staff",
                last_name=user_uuid.hex[:4],
                email=f"{user_uuid.hex[:10]}@example.com",
                mobile_no="0000000000",
            )
        )
        session.add(
            OrganizationMember(
                organization_id=org_id,
                user_member_id=login.id,
                role_id=role_id,
                status="active" if member_active else "inactive",
                is_active=member_active,
                is_demo=False,
            )
        )
        await session.commit()
    return user_uuid


async def _make_conversation(org_id: uuid.UUID) -> uuid.UUID:
    from tests.conftest import TestSession

    async with TestSession() as session:
        conv = Conversation(
            org_id=org_id,
            channel=ConversationChannel.whatsapp,
            external_id=f"+9198{uuid.uuid4().int % 10**8:08d}",
        )
        session.add(conv)
        await session.commit()
        return conv.id


async def _make_rule(org_id: uuid.UUID, strategy: AssignmentStrategy, config: dict) -> None:
    from tests.conftest import TestSession

    async with TestSession() as session:
        session.add(
            WhatsAppAssignmentRule(
                org_id=org_id, name=strategy.value, strategy=strategy, config=config
            )
        )
        await session.commit()


async def _dispatch(conv_id: uuid.UUID) -> uuid.UUID | None:
    """Run the assignment pipeline with no request context set, so only
    the engine's explicit org filters scope it."""
    from tests.conftest import TestSession

    async with TestSession() as session:
        conv = await session.get(Conversation, conv_id)
        assert conv is not None
        return await assignment_engine.dispatch_assignment(session, conversation=conv)


@pytest.mark.asyncio
async def test_filter_keeps_only_active_members_of_the_org_in_order(layered_client):
    org_a, role_a = await _make_org()
    org_b, role_b = await _make_org()
    a1 = await _make_member(org_a, role_a)
    a2 = await _make_member(org_a, role_a)
    a_left = await _make_member(org_a, role_a, member_active=False)
    a_locked = await _make_member(org_a, role_a, login_active=False)
    b1 = await _make_member(org_b, role_b)
    from tests.conftest import TestSession

    async with TestSession() as session:
        result = await users_da.filter_active_member_uuids(
            session, org_id=org_a, user_uuids=[b1, a2, a_left, a1, a_locked]
        )

    assert result == [a2, a1]


@pytest.mark.asyncio
async def test_round_robin_skips_a_user_from_another_org(layered_client):
    org_a, role_a = await _make_org()
    org_b, role_b = await _make_org()
    a1 = await _make_member(org_a, role_a)
    b1 = await _make_member(org_b, role_b)
    await _make_rule(
        org_a,
        AssignmentStrategy.round_robin,
        {"eligible_user_ids": [str(b1), str(a1)]},
    )

    picks = [await _dispatch(await _make_conversation(org_a)) for _ in range(3)]

    assert picks == [a1, a1, a1]


@pytest.mark.asyncio
async def test_load_balanced_with_only_foreign_users_picks_nobody(layered_client):
    org_a, _ = await _make_org()
    org_b, role_b = await _make_org()
    b1 = await _make_member(org_b, role_b)
    await _make_rule(
        org_a,
        AssignmentStrategy.load_balanced,
        {"eligible_user_ids": [str(b1)], "cap_per_user": None},
    )

    assert await _dispatch(await _make_conversation(org_a)) is None


@pytest.mark.asyncio
async def test_tag_based_mapping_to_a_foreign_user_picks_nobody(layered_client):
    from tests.conftest import TestSession

    org_a, _ = await _make_org()
    org_b, role_b = await _make_org()
    b1 = await _make_member(org_b, role_b)
    conv_id = await _make_conversation(org_a)
    tag_id = uuid.uuid4()
    async with TestSession() as session:
        session.add(ConversationTag(id=tag_id, org_id=org_a, name="vip"))
        await session.flush()
        session.add(ConversationTagAssignment(org_id=org_a, conversation_id=conv_id, tag_id=tag_id))
        await session.commit()
    await _make_rule(org_a, AssignmentStrategy.tag_based, {"mapping": {str(tag_id): str(b1)}})

    assert await _dispatch(conv_id) is None


@pytest.mark.asyncio
async def test_team_based_picks_only_from_the_conversations_org(layered_client, monkeypatch):
    org_a, role_a = await _make_org()
    org_b, role_b = await _make_org()
    a1 = await _make_member(org_a, role_a)
    a2 = await _make_member(org_a, role_a)
    await _make_member(org_a, role_a, member_active=False)
    await _make_member(org_a, role_a, login_active=False)
    await _make_member(org_b, role_b)
    await _make_rule(org_a, AssignmentStrategy.team_based, {"team_id": str(uuid.uuid4())})
    seen: list[set[uuid.UUID]] = []

    def _capture(options):
        seen.append(set(options))
        return options[0]

    monkeypatch.setattr(assignment_engine.random, "choice", _capture)

    picked = await _dispatch(await _make_conversation(org_a))

    assert seen == [{a1, a2}]
    assert picked in {a1, a2}


@pytest.mark.asyncio
async def test_another_orgs_rule_never_fires(layered_client):
    org_a, role_a = await _make_org()
    org_b, _ = await _make_org()
    a1 = await _make_member(org_a, role_a)
    # Org B's rule even lists an org-A member — it must still not run on A's chat.
    await _make_rule(org_b, AssignmentStrategy.round_robin, {"eligible_user_ids": [str(a1)]})

    assert await _dispatch(await _make_conversation(org_a)) is None


@pytest.mark.asyncio
async def test_keyword_assign_only_assigns_eligible_users(layered_client):
    from tests.conftest import TestSession

    org_a, role_a = await _make_org()
    org_b, role_b = await _make_org()
    a1 = await _make_member(org_a, role_a)
    b1 = await _make_member(org_b, role_b)
    conv_id = await _make_conversation(org_a)

    async with TestSession() as session:
        conv = await session.get(Conversation, conv_id)
        await _action_assign_to_user(
            session, conversation=conv, config={"user_id": str(b1)}, rule_id=uuid.uuid4()
        )
        assert conv.assigned_to_id is None
        await _action_assign_to_user(
            session, conversation=conv, config={"user_id": str(a1)}, rule_id=uuid.uuid4()
        )
        assert conv.assigned_to_id == a1


@pytest.mark.asyncio
async def test_bot_handoff_never_assigns_a_foreign_user(layered_client):
    from tests.conftest import TestSession

    org_a, _ = await _make_org()
    org_b, role_b = await _make_org()
    b1 = await _make_member(org_b, role_b)
    conv_id = await _make_conversation(org_a)

    async with TestSession() as session:
        ctx = SimpleNamespace(
            session=session,
            run=SimpleNamespace(
                id=uuid.uuid4(), org_id=org_a, conversation_id=conv_id, contact_id=None
            ),
            node_config={"assign_mode": "specific", "user_id": str(b1)},
            run_context={},
            is_test=False,
        )
        result = await handoff_handle(ctx)

    async with TestSession() as session:
        conv = await session.get(Conversation, conv_id)
    assert result.end_run is True
    assert result.output["assigned_to_id"] is None
    assert conv.assigned_to_id is None


@pytest.mark.asyncio
async def test_manual_transfer_to_a_foreign_user_is_refused(layered_client, seeded_admin):
    org = seeded_admin["org"]
    user = seeded_admin["user"]
    await _grant(
        seeded_admin["role"].id,
        "conversations.read",
        "conversations.write",
        "conversations.assign_others",
    )
    token = await _login(
        layered_client, org_slug=org.slug, email=user.email, password=seeded_admin["password"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    org_b, role_b = await _make_org()
    b1 = await _make_member(org_b, role_b)
    conv_id = await _make_conversation(org.id)

    refused = await layered_client.patch(
        f"/api/v1/conversations/{conv_id}", json={"assigned_to_id": str(b1)}, headers=headers
    )
    taken = await layered_client.patch(
        f"/api/v1/conversations/{conv_id}",
        json={"assigned_to_id": str(user.legacy_uuid)},
        headers=headers,
    )

    assert refused.status_code == 422, refused.text
    assert "not an active member" in refused.json()["message"]
    assert taken.status_code == 200, taken.text
    assert taken.json()["assigned_to_id"] == str(user.legacy_uuid)
