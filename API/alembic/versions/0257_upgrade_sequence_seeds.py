"""upgrade_sequence_seeds — replace untouched placeholder seeds in existing orgs.

workflow-sequences Step 12, owner decision O2 = (a). Orgs created before
Step 11 hold the old placeholder versions of the four sequences (sends with
no template, no waits). Each copy that is still **untouched** — draft,
``current_version = 1``, never ran, and still has a send step without a
template — is replaced in place by the ready-made sequence:

- the org gets the sequence email templates (found by ``seed_key``; a taken
  name gets a numbered suffix, never adopts an existing template);
- the workflow gets the new graph (waits at 10:00 org time, templates wired),
  stop rules, re-enrolment rule, marketing flag and description, and the
  new name unless another workflow in the org already uses it;
- a version-2 row records the upgrade.

Anything an owner edited, activated or ran is left alone. The other old
placeholder seeds (whose trigger never fires) are **not** touched — the
Step 12 report gives SQL to list them so the owner decides.

Pure sync SQL through the migration connection (same constraint as
``0187`` / ``0220``); template content and graphs come from the pure
``core.workflows.sequence_seeds`` module.

Downgrade is a no-op: the upgraded drafts are ordinary drafts and putting
the placeholders back would only reintroduce workflows that can't run.

Revision ID: 0257_upgrade_sequence_seeds
Revises: 0256_template_seed_key
Create Date: 2026-12-01 23:00:00.000000

"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op
from src.app.core.workflows import sequence_seeds as seeds

revision: str = "0257_upgrade_sequence_seeds"
down_revision: str | None = "0256_template_seed_key"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.workflows.upgrade_sequence_seeds")

#: Old placeholder seed name → ready-made sequence gallery id.
_OLD_NAMES: dict[str, str] = {
    "New Customer Welcome (5-touch over 30 days)": "customer.welcome_30d",
    "Hot Lead Nurture (score ≥75)": "lead.new_nurture",
    "Stale Lead Recovery (30 / 60 / 90 days)": "lead.stale_recovery",
    "Invoice Overdue Escalation (7 / 14 / 30 days)": "invoice.payment_reminders",
}


def _is_placeholder(graph: Any) -> bool:
    """Still the old seed: a send step with no template picked."""
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    return any(
        str(n.get("type", "")).startswith("send.")
        and not (n.get("config") or {}).get("template_id")
        for n in nodes or []
        if isinstance(n, dict)
    )


def _ensure_templates(bind, templates: sa.Table, versions: sa.Table, org_id) -> dict[str, str]:
    keys = [t.seed_key for t in seeds.TEMPLATES]
    ids = {
        row.seed_key: str(row.id)
        for row in bind.execute(
            sa.select(templates.c.id, templates.c.seed_key).where(
                templates.c.org_id == org_id, templates.c.seed_key.in_(keys)
            )
        )
    }
    missing = [t for t in seeds.TEMPLATES if t.seed_key not in ids]
    if not missing:
        return ids
    taken = {
        name.lower()
        for (name,) in bind.execute(
            sa.select(templates.c.name).where(
                templates.c.org_id == org_id, templates.c.channel == "email"
            )
        )
    }
    for seed in missing:
        name = seeds.free_name(seed.name, taken)
        taken.add(name.lower())
        variables = seeds.template_variables(seed)
        template_id = uuid.uuid4()
        bind.execute(
            templates.insert().values(
                id=template_id,
                org_id=org_id,
                channel="email",
                name=name,
                category=seed.category,
                language="en",
                body_text=seed.body,
                subject=seed.subject,
                variables=variables,
                internal_status="published",
                external_status="n_a",
                current_version=1,
                seed_key=seed.seed_key,
            )
        )
        bind.execute(
            versions.insert().values(
                id=uuid.uuid4(),
                org_id=org_id,
                template_id=template_id,
                version=1,
                body_text=seed.body,
                subject=seed.subject,
                variables=variables,
                change_note="Seeded for a ready-made sequence",
            )
        )
        ids[seed.seed_key] = str(template_id)
    return ids


def upgrade() -> None:
    bind = op.get_bind()
    meta = sa.MetaData()
    templates = sa.Table("tbl_message_templates", meta, autoload_with=bind)
    versions = sa.Table("tbl_message_template_versions", meta, autoload_with=bind)
    workflows = sa.Table("tbl_workflows", meta, autoload_with=bind)
    workflow_versions = sa.Table("tbl_workflow_versions", meta, autoload_with=bind)

    rows = bind.execute(
        sa.text(
            """
            SELECT w.id, w.org_id, w.name, w.graph
              FROM tbl_workflows w
             WHERE w.name = ANY(:names)
               AND w.status = 'draft'
               AND w.current_version = 1
               AND NOT EXISTS (SELECT 1 FROM tbl_workflow_runs r WHERE r.workflow_id = w.id)
            """
        ),
        {"names": list(_OLD_NAMES)},
    ).all()

    upgraded = 0
    for row in rows:
        if not _is_placeholder(row.graph):
            continue
        seq = seeds.SEQUENCES_BY_GALLERY_ID[_OLD_NAMES[row.name]]
        template_ids = _ensure_templates(bind, templates, versions, row.org_id)
        graph, goal_node_id = seeds.build_graph(seq, template_ids)
        name_clash = bind.execute(
            sa.select(workflows.c.id).where(
                workflows.c.org_id == row.org_id,
                sa.func.lower(workflows.c.name) == seq.name.lower(),
                workflows.c.id != row.id,
            )
        ).first()
        bind.execute(
            workflows.update()
            .where(workflows.c.id == row.id)
            .values(
                name=row.name if name_clash else seq.name,
                description=seq.description,
                category=seq.category,
                graph=graph,
                goal_node_id=goal_node_id,
                enabled_event_types=[seq.trigger_event_type],
                re_enrollment_rule=seq.re_enrollment_rule,
                is_marketing=seq.is_marketing,
                stop_rules=list(seq.stop_rules),
                current_version=2,
                updated_at=sa.func.now(),
            )
        )
        bind.execute(
            workflow_versions.insert().values(
                id=uuid.uuid4(),
                org_id=row.org_id,
                workflow_id=row.id,
                version=2,
                graph=graph,
                change_note="Upgraded to the ready-made sequence (workflow-sequences)",
            )
        )
        upgraded += 1
    logger.info("upgrade_sequence_seeds upgraded=%d candidates=%d", upgraded, len(rows))


def downgrade() -> None:
    """No-op — see the module docstring."""
