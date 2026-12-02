"""Service layer for the pipelines engine.

Four public entry points:

- **`list_pipelines`** / **`get_pipeline_by_key`** — reads with eager-loaded
  stages, ordered by `display_order`.
- **`update_stage`** — applies label/color/order edits. When the caller
  changes `display_order` and the slot is taken, the existing stage at
  that slot is moved into the vacated slot ("trade places"). Both
  updates happen in one transaction; the `(pipeline_id, display_order)`
  unique constraint is `INITIALLY DEFERRED` so the mid-statement
  collision is fine.
- **`move_card`** — generic helper any pipeline-tracked entity (Leads
  in 2.11, Custom Orders in 4.8) calls to change its `pipeline_stage`
  column. Writes both an activity row (`type='status_change'`) and an
  audit log. Card tables register themselves with
  `register_pipeline_table('leads')` so the helper never executes raw
  SQL against an unknown table name.

`register_pipeline_table` is the registry mechanism for the allowlist
— modules call it at import time. We do NOT pre-populate any names
here, because doing so would re-introduce the cross-layer knowledge
the registry is designed to avoid.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core import activities, audit
from src.app.core.pipelines import data_access as _da
from src.app.core.pipelines.models import Pipeline, PipelineStage
from src.app.core.pipelines.schemas import StageCreate, StageUpdate

logger = logging.getLogger(__name__)


# Modules that own pipeline-tracked tables call register_pipeline_table()
# from their __init__.py at import time. Empty by default — Step 2.11
# (Leads) is the first known consumer.
#
# Maps card_table (physical name, e.g. ``tbl_leads``) → activity
# entity_type (friendly name the activities module + timeline UI use,
# e.g. ``lead``). ``move_card`` logs status_change activities under the
# friendly name so the lead-detail timeline can find them.
_PIPELINE_TRACKED_TABLES: dict[str, str] = {}

# Defensive: only allow simple ASCII identifiers as registered table
# names. The names land inside a raw SQL UPDATE, so this is the second
# line of defence after the registry check.
_TABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")

# Slug derivation for new stage keys: lowercase, collapse runs of
# non-alphanumerics into a single underscore, trim leading/trailing
# underscores. Length-capped to fit the `key VARCHAR(64)` column.
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _slugify_stage_key(name: str) -> str:
    s = _SLUG_NON_ALNUM_RE.sub("_", name.lower()).strip("_")
    return s[:64]


def register_pipeline_table(name: str, *, activity_entity_type: str) -> None:
    """Register a table name that `move_card` is allowed to UPDATE.

    ``activity_entity_type`` is the friendly key the activities module
    uses (e.g. ``lead``, ``walk_in``) — status_change rows are stamped
    with it so the entity's timeline can fetch them.

    Modules call this on import. Idempotent. Raises ValueError if the
    name doesn't match the SQL-safe identifier pattern.
    """
    if not _TABLE_NAME_RE.match(name):
        raise ValueError(f"pipeline-tracked table name {name!r} must match [a-z][a-z0-9_]*")
    _PIPELINE_TRACKED_TABLES[name] = activity_entity_type


async def list_pipelines(session: AsyncSession) -> list[Pipeline]:
    return await _da.list_pipelines_with_stages(session)


async def get_pipeline_by_key(
    session: AsyncSession, *, key: str, org_id: uuid.UUID | None = None
) -> Pipeline | None:
    return await _da.get_pipeline_by_key_with_stages(session, key, org_id=org_id)


async def get_pipeline_by_id(session: AsyncSession, *, pipeline_id: uuid.UUID) -> Pipeline | None:
    return await _da.get_pipeline_by_id_with_stages(session, pipeline_id)


async def get_stage(session: AsyncSession, stage_id: uuid.UUID) -> PipelineStage | None:
    return await _da.get_stage_by_id(session, stage_id)


def _stage_snapshot(s: PipelineStage) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "pipeline_id": str(s.pipeline_id),
        "key": s.key,
        "name": s.name,
        "color": s.color,
        "display_order": s.display_order,
        "is_won": s.is_won,
        "is_lost": s.is_lost,
    }


async def update_stage(
    session: AsyncSession,
    *,
    pipeline_key: str,
    stage_id: uuid.UUID,
    payload: StageUpdate,
) -> PipelineStage:
    """Update label / color / display_order on one stage."""
    pipeline = await get_pipeline_by_key(session, key=pipeline_key)
    if pipeline is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="pipeline not found")

    stage = await get_stage(session, stage_id)
    if stage is None or stage.pipeline_id != pipeline.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="stage not found in this pipeline",
        )

    before = _stage_snapshot(stage)
    changes = payload.model_dump(exclude_unset=True)

    if "display_order" in changes:
        new_order = changes["display_order"]
        if new_order != stage.display_order:
            existing = await _da.find_stage_at_order(
                session,
                pipeline_id=pipeline.id,
                display_order=new_order,
                exclude_id=stage.id,
            )
            if existing is not None:
                # "Trade places": existing stage takes the vacated slot.
                existing.display_order = stage.display_order

    for key, value in changes.items():
        setattr(stage, key, value)
    await session.commit()
    await session.refresh(stage)

    await audit.log(
        "pipelines.stage_updated",
        entity_type="pipeline_stage",
        entity_id=stage.id,
        before=before,
        after=_stage_snapshot(stage),
    )
    return stage


async def create_stage(
    session: AsyncSession,
    *,
    pipeline_key: str,
    payload: StageCreate,
) -> PipelineStage:
    """Insert a new stage into `pipeline_key`."""
    pipeline = await get_pipeline_by_key(session, key=pipeline_key)
    if pipeline is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="pipeline not found")

    new_key = _slugify_stage_key(payload.name)
    if not new_key:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="name does not yield a valid stage key after slugification",
        )

    existing_keys = {s.key for s in pipeline.stages}
    if new_key in existing_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"stage key {new_key!r} already exists in this pipeline",
        )

    if payload.after_stage_key is not None:
        anchor = next(
            (s for s in pipeline.stages if s.key == payload.after_stage_key),
            None,
        )
        if anchor is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"after_stage_key {payload.after_stage_key!r} is not a "
                    f"stage in pipeline {pipeline_key!r}"
                ),
            )
        insert_at = anchor.display_order + 1
        # Shift every stage at or beyond the new slot up by 1. The
        # `(pipeline_id, display_order)` unique constraint is INITIALLY
        # DEFERRED so the mid-statement collision is acceptable.
        for s in pipeline.stages:
            if s.display_order >= insert_at:
                s.display_order = s.display_order + 1
    else:
        max_order = max((s.display_order for s in pipeline.stages), default=-1)
        insert_at = max_order + 1

    stage = PipelineStage(
        org_id=pipeline.org_id,
        pipeline_id=pipeline.id,
        key=new_key,
        name=payload.name,
        color=payload.color,
        display_order=insert_at,
        is_won=False,
        is_lost=False,
    )
    _da.insert_pipeline_stage(session, stage)
    await session.commit()
    await session.refresh(stage)

    await audit.log(
        "pipelines.stage_created",
        entity_type="pipeline_stage",
        entity_id=stage.id,
        after=_stage_snapshot(stage),
    )
    return stage


async def delete_stage(
    session: AsyncSession,
    *,
    pipeline_key: str,
    stage_id: uuid.UUID,
    move_leads_to: str | None = None,
) -> None:
    """Delete a stage, relocating any cards that reference its key."""
    pipeline = await get_pipeline_by_key(session, key=pipeline_key)
    if pipeline is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="pipeline not found")

    stage = await get_stage(session, stage_id)
    if stage is None or stage.pipeline_id != pipeline.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="stage not found in this pipeline",
        )

    if stage.is_won or stage.is_lost:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="cannot delete a won/lost stage",
        )

    if move_leads_to is not None:
        if move_leads_to == stage.key:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="move_leads_to cannot be the stage being deleted",
            )
        target_exists = any(s.key == move_leads_to for s in pipeline.stages)
        if not target_exists:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"move_leads_to {move_leads_to!r} is not a stage in pipeline {pipeline_key!r}"
                ),
            )

    # Tally cards across every registered pipeline-tracked table.
    cards_in_stage = 0
    for table in _PIPELINE_TRACKED_TABLES:
        cards_in_stage += await _da.count_cards_in_stage_for_table(
            session, table=table, key=stage.key
        )

    if cards_in_stage > 0 and move_leads_to is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "cards_in_stage": cards_in_stage,
                "must_provide": "move_leads_to",
            },
        )

    before = _stage_snapshot(stage)
    cards_moved_count = 0
    if cards_in_stage > 0 and move_leads_to is not None:
        for table in _PIPELINE_TRACKED_TABLES:
            cards_moved_count += await _da.relocate_cards_for_table(
                session,
                table=table,
                from_key=stage.key,
                to_key=move_leads_to,
            )

    await _da.delete_pipeline_stage_row(session, stage)
    await session.commit()

    await audit.log(
        "pipelines.stage_deleted",
        entity_type="pipeline_stage",
        entity_id=stage_id,
        before=before,
        after={
            "cards_moved_count": cards_moved_count,
            "cards_moved_to": move_leads_to,
        },
    )


async def move_card(
    session: AsyncSession,
    *,
    pipeline_key: str,
    card_table: str,
    card_id: uuid.UUID,
    to_stage_key: str,
    user_id: uuid.UUID | None = None,
) -> None:
    """Generic helper: move a row in `card_table` to `to_stage_key`."""
    if card_table not in _PIPELINE_TRACKED_TABLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(f"card_table {card_table!r} is not a registered pipeline-tracked table"),
        )

    pipeline = await get_pipeline_by_key(session, key=pipeline_key)
    if pipeline is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"pipeline {pipeline_key!r} not found",
        )

    valid_stage_keys = {s.key for s in pipeline.stages}
    if to_stage_key not in valid_stage_keys:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(f"stage {to_stage_key!r} is not part of pipeline {pipeline_key!r}"),
        )

    # Read current stage first so we can stamp before/after on audit.
    from_stage_key = await _da.read_card_pipeline_stage(session, table=card_table, card_id=card_id)
    if from_stage_key is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{card_table} row {card_id} not found",
        )

    if from_stage_key == to_stage_key:
        # Idempotent: nothing to log.
        return

    await _da.update_card_pipeline_stage(
        session, table=card_table, card_id=card_id, to_key=to_stage_key
    )
    await session.commit()

    await activities.log(
        entity_type=_PIPELINE_TRACKED_TABLES[card_table],
        entity_id=card_id,
        type=activities.ActivityType.status_change,
        payload={
            "pipeline": pipeline_key,
            "from": from_stage_key,
            "to": to_stage_key,
        },
        user_id=user_id,
    )
    await audit.log(
        "pipelines.card_moved",
        entity_type=card_table,
        entity_id=card_id,
        before={"pipeline": pipeline_key, "stage": from_stage_key},
        after={"pipeline": pipeline_key, "stage": to_stage_key},
        user_id=user_id,
    )


__all__ = [
    "create_stage",
    "delete_stage",
    "get_pipeline_by_id",
    "get_pipeline_by_key",
    "get_stage",
    "list_pipelines",
    "move_card",
    "register_pipeline_table",
    "update_stage",
]
