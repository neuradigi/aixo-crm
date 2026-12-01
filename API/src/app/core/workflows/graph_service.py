"""Org-bound graph checks (``tasks/workflow-builder-contract`` D4).

:func:`validate_graph_with_db` is the validation entry point for every
save path: the pure checks of :func:`graph.validate_graph`, then — in
the live tier — every id a step holds must belong to the organization.
The ids come from the config models' annotations
(:func:`actions.iter_org_refs`) and are read with one query per kind.
A draft may still hold an id that's gone (a person who left, a deleted
template); it can't go live until the step is fixed.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.templates import data_access as templates_da
from src.app.core.users import data_access as users_da
from src.app.core.workflows import data_access as _da
from src.app.core.workflows.actions import IdKind, get_spec, iter_org_refs
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.schemas import WorkflowGraph

IdFilter = Callable[[AsyncSession, uuid.UUID, list[uuid.UUID]], Awaitable[Collection[uuid.UUID]]]


async def _users(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await users_da.filter_active_member_uuids(session, org_id=org_id, user_uuids=ids)


async def _roles(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await users_da.filter_role_ids_in_org(session, org_id=org_id, role_ids=ids)


async def _workflows(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await _da.filter_workflow_ids_in_org(session, org_id=org_id, workflow_ids=ids)


async def _templates(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await templates_da.filter_template_ids_in_org(session, org_id=org_id, template_ids=ids)


#: The ids of each kind that belong to the org (users: active members).
ID_FILTERS: dict[IdKind, IdFilter] = {
    IdKind.user: _users,
    IdKind.role: _roles,
    IdKind.workflow: _workflows,
    IdKind.template: _templates,
}


@dataclass(frozen=True, slots=True)
class _Ref:
    node_id: str
    node_type: str
    field: str
    kind: IdKind
    value: uuid.UUID


def _send_template_ref(node_id: str, node_type: str, config: dict) -> _Ref:
    """Send steps get their config model with the template picker
    (plan step 14); until then their ``template_id`` is read here."""
    raw = config.get("template_id")
    if raw is None or raw == "":
        raise InvalidGraph(f"send node '{node_id}' missing config.template_id")
    try:
        value = uuid.UUID(str(raw))
    except (ValueError, TypeError) as exc:
        raise InvalidGraph(f"send node '{node_id}' has malformed template_id") from exc
    return _Ref(node_id, node_type, "template_id", IdKind.template, value)


def _org_refs(graph: WorkflowGraph) -> list[_Ref]:
    """Every org id in a graph that passed the live tier."""
    refs: list[_Ref] = []
    for node in graph.nodes:
        spec = get_spec(node.type)
        config = node.config or {}
        if spec is not None and spec.config_model is not None:
            model = spec.config_model.model_validate(config)
            refs.extend(
                _Ref(node.id, node.type, path, kind, value)
                for path, kind, value in iter_org_refs(model)
            )
        elif node.type.startswith("send."):
            refs.append(_send_template_ref(node.id, node.type, config))
    return refs


async def _first_foreign(
    session: AsyncSession, *, org_id: uuid.UUID, refs: list[_Ref]
) -> _Ref | None:
    by_kind: dict[IdKind, list[_Ref]] = defaultdict(list)
    for ref in refs:
        by_kind[ref.kind].append(ref)
    for kind, kind_refs in by_kind.items():
        ids = list({ref.value for ref in kind_refs})
        found = set(await ID_FILTERS[kind](session, org_id, ids))
        for ref in kind_refs:
            if ref.value not in found:
                return ref
    return None


async def validate_graph_with_db(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    graph: WorkflowGraph,
    goal_node_id: str | None = None,
    live: bool = False,
) -> None:
    """Pure checks in both tiers; in the live tier also the org check
    on every id the graph holds. Raises :class:`InvalidGraph` naming
    the node and field."""
    validate_graph(graph, goal_node_id=goal_node_id, live=live)
    if not live:
        return
    refs = _org_refs(graph)
    if not refs:
        return
    foreign = await _first_foreign(session, org_id=org_id, refs=refs)
    if foreign is not None:
        raise InvalidGraph(
            f"node '{foreign.node_id}' ('{foreign.node_type}') {foreign.field}: "
            "not found in this organization"
        )


__all__ = ["ID_FILTERS", "validate_graph_with_db"]
