"""Add ``chatbot`` to the ``lead_source`` Postgres enum.

The chatbot "Create Lead" step had no lead source of its own: it sent
its free-text label ("chatbot", "chatbot:lead_qualification") as the
source, which the enum rejected, so every bot-created lead failed and
the bot stopped silently. Bot leads now go through the shared intake
with ``source=chatbot``; the step's label is kept on the lead's
attribution.

Adding the value in its own migration + autocommit block is required
because Postgres refuses to reference a newly-added enum value inside
the same transaction that added it (same as 0207).

Revision ID: 0266_add_chatbot_leadsrc
Revises:     0265_generic_form_interest
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0266_add_chatbot_leadsrc"
down_revision: str | None = "0265_generic_form_interest"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE lead_source ADD VALUE IF NOT EXISTS 'chatbot'")


def downgrade() -> None:
    # Postgres has no DROP VALUE — removing it would mean rebuilding the
    # enum type and rewriting every column that uses it, and rows already
    # carry the value. Deliberately a no-op (same as 0207); the extra
    # value is harmless on a downgraded schema.
    pass
