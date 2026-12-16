"""generic_form_interest — drop the furniture options from seeded forms.

Every website form was seeded with an "Interested in" dropdown of
furniture choices (Sofas, Beds, Dining, Wardrobes, Other) — core must
stay vertical-agnostic, and any other answer was rejected with a 422.
The seed is now a free-text field the owner can turn into a dropdown
by typing options in Settings → Forms.

A form is changed only while its interest field is exactly the seeded
dropdown (same options, same order) and none of its tag rules reads
the interest answer; anything an owner edited is left alone. The
field keeps its label, order and required flag.

Downgrade puts the furniture dropdown back on interest fields that
still match the new seed exactly.

Revision ID: 0265_generic_form_interest
Revises: 0264_fix_auto_triage_seed
Create Date: 2026-12-16 10:30:00.000000

"""

from __future__ import annotations

import copy
import logging
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "0265_generic_form_interest"
down_revision: str | None = "0264_fix_auto_triage_seed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.embed.generic_form_interest")

_KEY = "interest"
_OLD_OPTIONS = ["Sofas", "Beds", "Dining", "Wardrobes", "Other"]
_OLD_PLACEHOLDER = "Sofa, Bed, Wardrobe…"
_NEW_PLACEHOLDER = "What are you looking for?"


def _is_old_seed(field: dict[str, Any]) -> bool:
    return field.get("field_type") == "select" and field.get("options") == _OLD_OPTIONS


def _is_new_seed(field: dict[str, Any]) -> bool:
    return (
        field.get("field_type") == "text"
        and not field.get("options")
        and field.get("placeholder") == _NEW_PLACEHOLDER
    )


def _tag_rules_read_interest(config: dict[str, Any]) -> bool:
    rules = config.get("tag_rules")
    answers = rules.get("answers") if isinstance(rules, dict) else None
    return isinstance(answers, list) and any(
        isinstance(rule, dict) and rule.get("question_key") == _KEY for rule in answers
    )


def _rewrite(match, replace) -> int:
    """Apply ``replace`` to every interest field ``match`` accepts, one
    UPDATE per changed form. Returns the number of forms changed."""
    bind = op.get_bind()
    meta = sa.MetaData()
    forms = sa.Table("tbl_widget_configs", meta, autoload_with=bind)

    changed = 0
    for row in bind.execute(sa.select(forms.c.id, forms.c.config)).all():
        config = row.config if isinstance(row.config, dict) else None
        fields = config.get("fields") if config is not None else None
        if not isinstance(fields, list) or _tag_rules_read_interest(config):
            continue
        new_fields = [
            replace(f) if isinstance(f, dict) and f.get("key") == _KEY and match(f) else f
            for f in fields
        ]
        if new_fields == fields:
            continue
        new_config = copy.deepcopy(config)
        new_config["fields"] = new_fields
        bind.execute(forms.update().where(forms.c.id == row.id).values(config=new_config))
        changed += 1
    return changed


def upgrade() -> None:
    def to_text(field: dict[str, Any]) -> dict[str, Any]:
        return {**field, "field_type": "text", "options": None, "placeholder": _NEW_PLACEHOLDER}

    logger.info("generic_form_interest upgraded=%d", _rewrite(_is_old_seed, to_text))


def downgrade() -> None:
    def to_select(field: dict[str, Any]) -> dict[str, Any]:
        return {
            **field,
            "field_type": "select",
            "options": list(_OLD_OPTIONS),
            "placeholder": _OLD_PLACEHOLDER,
        }

    logger.info("generic_form_interest restored=%d", _rewrite(_is_new_seed, to_select))
