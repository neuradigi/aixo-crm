"""preset_wa_tpl_for_meta — get the preset WhatsApp templates approvable.

Every org was seeded with four WhatsApp preset workflows (Appointment
Booked, Appointment Reminder 24h / 1h, Contact Birthday) switched on,
but their templates were never sent to Meta, so every run skipped with
``template_not_approved`` and nobody was told. They also could not be
sent as seeded: Meta only takes lowercase snake_case names, and refuses
a body that ends with a variable ("… — {{ org.name }}").

Now the templates are submitted automatically once WhatsApp is
connected (and by the hourly refresh), and a preset turns itself on
when Meta approves its template. For existing orgs this migration:

* renames each still-unsubmitted preset template (``external_status =
  n_a``) to its Meta-valid name, unless the org already uses that
  name, and rewrites the body to the Meta-valid wording when it is
  still exactly the seeded text (new version row);
* pauses each active preset whose WhatsApp template isn't approved —
  it was skipping every run anyway, and it comes back on by itself
  once Meta approves.

Bodies are frozen here so later seed edits can't change what this
migration writes. Downgrade renames the templates back, restores the
seeded bodies it replaced (dropping its version rows) and switches the
waiting presets back on.

Revision ID: 0267_preset_wa_tpl_for_meta
Revises: 0266_add_chatbot_leadsrc
Create Date: 2026-12-16 12:00:00.000000

"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0267_preset_wa_tpl_for_meta"
down_revision: str | None = "0266_add_chatbot_leadsrc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.templates.preset_wa_tpl_for_meta")

_CHANGE_NOTE = "Meta-ready wording: the body no longer ends with a variable"
_PRESET_CATEGORY = "Preset Workflow"
_PRESET_WORKFLOWS = (
    "Appointment Booked",
    "Appointment Reminder 24h",
    "Appointment Reminder 1h",
    "Contact Birthday",
)

# (old name, new name, seeded body, Meta-ready body)
_TEMPLATES: tuple[tuple[str, str, str, str], ...] = (
    (
        "Appointment Booked",
        "appointment_booked",
        "Hi {{ contact.full_name }}, your appointment with {{ org.name }} is confirmed for "
        "{{ appointment.scheduled_at }} at {{ appointment.location }}. Reply to this message "
        "if you need to reschedule. — {{ org.name }}",
        "Hi {{ contact.full_name }}, your appointment with {{ org.name }} is confirmed for "
        "{{ appointment.scheduled_at }} at {{ appointment.location }}. Reply to this message "
        "if you need to reschedule.",
    ),
    (
        "Appointment Reminder 24h",
        "appointment_reminder_24h",
        "Hi {{ contact.full_name }}, this is a reminder that your appointment with "
        "{{ org.name }} is tomorrow at {{ appointment.scheduled_at }} "
        "({{ appointment.location }}). Reply to this message if anything changes. "
        "— {{ org.name }}",
        "Hi {{ contact.full_name }}, this is a reminder that your appointment with "
        "{{ org.name }} is tomorrow at {{ appointment.scheduled_at }} "
        "({{ appointment.location }}). Reply to this message if anything changes.",
    ),
    (
        "Appointment Reminder 1h",
        "appointment_reminder_1h",
        "Hi {{ contact.full_name }}, just a heads-up — your appointment with "
        "{{ org.name }} starts in about an hour at {{ appointment.location }}. See you soon! "
        "— {{ org.name }}",
        "Hi {{ contact.full_name }}, just a heads-up: your appointment with "
        "{{ org.name }} starts in about an hour at {{ appointment.location }}. See you soon!",
    ),
    (
        "Contact Birthday",
        "contact_birthday",
        "Happy birthday, {{ contact.full_name }}! Wishing you a wonderful year ahead from "
        "everyone at {{ org.name }}. — {{ org.name }}",
        "Happy birthday, {{ contact.full_name }}! Everyone at {{ org.name }} wishes you a "
        "wonderful year ahead.",
    ),
)

# Presets whose WhatsApp send step's template isn't approved by Meta.
_PRESETS_WAITING_ON_META = """
    w.category = :category
    AND w.name = ANY(:names)
    AND EXISTS (
        SELECT 1
          FROM jsonb_array_elements(
                 CASE WHEN jsonb_typeof(w.graph -> 'nodes') = 'array'
                      THEN w.graph -> 'nodes' ELSE '[]'::jsonb END
               ) n
          JOIN tbl_message_templates t
            ON t.id::text = n -> 'config' ->> 'template_id'
         WHERE n ->> 'type' = 'send.whatsapp'
           AND t.external_status <> 'approved'
    )
"""


def _rename(from_name: str, to_name: str, from_body: str, to_body: str, *, upgrading: bool) -> int:
    bind = op.get_bind()
    meta = sa.MetaData()
    templates = sa.Table("tbl_message_templates", meta, autoload_with=bind)
    versions = sa.Table("tbl_message_template_versions", meta, autoload_with=bind)

    rows = bind.execute(
        sa.select(
            templates.c.id,
            templates.c.org_id,
            templates.c.body_text,
            templates.c.current_version,
            templates.c.subject,
            templates.c.variables,
        ).where(
            templates.c.channel == "whatsapp",
            templates.c.name == from_name,
            templates.c.external_status == "n_a",
        )
    ).all()
    renamed = 0
    for row in rows:
        clash = bind.execute(
            sa.select(templates.c.id).where(
                templates.c.org_id == row.org_id,
                templates.c.channel == "whatsapp",
                sa.func.lower(templates.c.name) == to_name.lower(),
                templates.c.id != row.id,
            )
        ).first()
        if clash is not None:
            continue
        values: dict[str, object] = {"name": to_name, "updated_at": sa.func.now()}
        if row.body_text == from_body and upgrading:
            values["body_text"] = to_body
            values["current_version"] = row.current_version + 1
            bind.execute(
                versions.insert().values(
                    id=uuid.uuid4(),
                    org_id=row.org_id,
                    template_id=row.id,
                    version=row.current_version + 1,
                    body_text=to_body,
                    subject=row.subject,
                    variables=row.variables,
                    change_note=_CHANGE_NOTE,
                )
            )
        elif row.body_text == from_body and not upgrading:
            latest = bind.execute(
                sa.select(versions.c.id).where(
                    versions.c.template_id == row.id,
                    versions.c.version == row.current_version,
                    versions.c.change_note == _CHANGE_NOTE,
                )
            ).first()
            if latest is not None:
                bind.execute(versions.delete().where(versions.c.id == latest.id))
                values["body_text"] = to_body
                values["current_version"] = row.current_version - 1
        bind.execute(templates.update().where(templates.c.id == row.id).values(**values))
        renamed += 1
    return renamed


def upgrade() -> None:
    renamed = sum(
        _rename(old, new, old_body, new_body, upgrading=True)
        for old, new, old_body, new_body in _TEMPLATES
    )
    paused = op.get_bind().execute(
        sa.text(
            "UPDATE tbl_workflows w SET status = 'paused', updated_at = now() "
            f"WHERE w.status = 'active' AND {_PRESETS_WAITING_ON_META}"
        ),
        {"category": _PRESET_CATEGORY, "names": list(_PRESET_WORKFLOWS)},
    )
    logger.info("preset_wa_tpl_for_meta renamed=%d paused=%d", renamed, paused.rowcount or 0)


def downgrade() -> None:
    for old, new, old_body, new_body in _TEMPLATES:
        _rename(new, old, new_body, old_body, upgrading=False)
    op.get_bind().execute(
        sa.text(
            "UPDATE tbl_workflows w SET status = 'active', updated_at = now() "
            f"WHERE w.status = 'paused' AND {_PRESETS_WAITING_ON_META}"
        ),
        {"category": _PRESET_CATEGORY, "names": list(_PRESET_WORKFLOWS)},
    )
