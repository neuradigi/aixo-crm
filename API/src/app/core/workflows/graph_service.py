"""Org-bound graph checks (``tasks/workflow-builder-contract`` D4).

:func:`validate_graph_with_db` is the validation entry point for every
save path: the pure checks of :func:`graph.validate_graph`, then — in
the live tier — every id a step holds must belong to the organization.
:func:`clear_foreign_ids` is the importer's side of the same rule. The
ids come from the config models' annotations
(:func:`actions.iter_org_refs`) and are read with one query per kind.
A draft may still hold an id that's gone (a person who left, a deleted
template); it can't go live until the step is fixed. The live tier also
checks the settings keyed by name rather than id — an Update field
step's custom field and value, a Move stage step's stage — that a send
step's template can go out on its channel (D13), and refuses
"Enroll in workflow" links that would make active workflows enroll each
other in a circle (D6).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.contacts.groups import data_access as groups_da
from src.app.core.custom_fields import data_access as custom_fields_da
from src.app.core.leads import service as leads_service
from src.app.core.templates import data_access as templates_da
from src.app.core.users import data_access as users_da
from src.app.core.workflows import data_access as _da
from src.app.core.workflows.actions import ConfigPath, IdKind, get_spec, iter_org_refs
from src.app.core.workflows.actions.records import custom_field_key, custom_value_problem
from src.app.core.workflows.actions.send import SEND_STEP_CHANNELS, send_blocker
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.schemas import ClearedSetting, GraphNode, WorkflowGraph

IdFilter = Callable[[AsyncSession, uuid.UUID, list[uuid.UUID]], Awaitable[Collection[uuid.UUID]]]


async def _users(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await users_da.filter_active_member_uuids(session, org_id=org_id, user_uuids=ids)


async def _roles(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await users_da.filter_role_ids_in_org(session, org_id=org_id, role_ids=ids)


async def _workflows(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await _da.filter_workflow_ids_in_org(session, org_id=org_id, workflow_ids=ids)


async def _templates(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await templates_da.filter_template_ids_in_org(session, org_id=org_id, template_ids=ids)


async def _contact_groups(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID]):
    return await groups_da.filter_static_group_ids_in_org(session, org_id=org_id, group_ids=ids)


#: The ids of each kind that belong to the org (users: active members;
#: contact groups: static ones — a dynamic group's members can't be set).
ID_FILTERS: dict[IdKind, IdFilter] = {
    IdKind.user: _users,
    IdKind.role: _roles,
    IdKind.workflow: _workflows,
    IdKind.template: _templates,
    IdKind.contact_group: _contact_groups,
}


@dataclass(frozen=True, slots=True)
class _Ref:
    node: GraphNode
    path: ConfigPath
    field: str
    kind: IdKind
    #: ``None`` when the saved value isn't an id at all.
    value: uuid.UUID | None


def _send_template_ref(node: GraphNode, *, live: bool) -> _Ref | None:
    """The ``template_id`` of a send step without a config model (the
    channels that can't be added yet, D8), so import still clears a
    foreign one."""
    raw = node.config.get("template_id")
    if raw is None or raw == "":
        if live:
            raise InvalidGraph(f"send node '{node.id}' missing config.template_id")
        return None
    try:
        value: uuid.UUID | None = uuid.UUID(str(raw))
    except (ValueError, TypeError) as exc:
        if live:
            raise InvalidGraph(f"send node '{node.id}' has malformed template_id") from exc
        value = None
    return _Ref(node, ("template_id",), "template_id", IdKind.template, value)


def _org_refs(graph: WorkflowGraph, *, live: bool) -> list[_Ref]:
    """Every org id the graph's steps hold."""
    refs: list[_Ref] = []
    for node in graph.nodes:
        spec = get_spec(node.type)
        if spec is not None and spec.config_model is not None:
            refs.extend(
                _Ref(node, ref.path, ref.field, ref.kind, ref.value)
                for ref in iter_org_refs(spec.config_model, node.config)
            )
        elif node.type.startswith("send."):
            ref = _send_template_ref(node, live=live)
            if ref is not None:
                refs.append(ref)
    return refs


async def _foreign_refs(
    session: AsyncSession, *, org_id: uuid.UUID, refs: list[_Ref]
) -> list[_Ref]:
    """The refs whose id isn't in ``org_id`` — one query per kind."""
    by_kind: dict[IdKind, list[_Ref]] = defaultdict(list)
    for ref in refs:
        by_kind[ref.kind].append(ref)
    foreign: list[_Ref] = []
    for kind, kind_refs in by_kind.items():
        ids = list({ref.value for ref in kind_refs if ref.value is not None})
        found = set(await ID_FILTERS[kind](session, org_id, ids)) if ids else set()
        foreign.extend(ref for ref in kind_refs if ref.value not in found)
    return foreign


#: Update field steps -> the record whose field they set.
_UPDATE_FIELD_ENTITY = {
    "record.update_contact_field": "contact",
    "record.update_lead_field": "lead",
}
_MOVE_STAGE_TYPE = "record.update_lead_stage"


def _bad_setting(node: GraphNode, setting: str, problem: str) -> InvalidGraph:
    return InvalidGraph(f"node '{node.id}' ('{node.type}') {setting}: {problem}")


async def _check_custom_fields(
    session: AsyncSession, *, org_id: uuid.UUID, graph: WorkflowGraph
) -> None:
    """An Update field step's custom field is one of the org's (shown on
    its forms) and the value fits the field's type and choices."""
    picks: list[tuple[GraphNode, str, str]] = []
    for node in graph.nodes:
        entity = _UPDATE_FIELD_ENTITY.get(node.type)
        key = custom_field_key(str(node.config.get("field_path") or "")) if entity else None
        if entity and key:
            picks.append((node, entity, key))
    if not picks:
        return
    definitions = await custom_fields_da.list_fields_by_entities(
        session, entity_types=sorted({entity for _, entity, _ in picks}), org_id=org_id
    )
    by_key = {(d.entity_type, d.field_key): d for d in definitions}
    for node, entity, key in picks:
        definition = by_key.get((entity, key))
        if definition is None:
            raise _bad_setting(node, "field_path", "not found in this organization")
        problem = custom_value_problem(
            definition.field_type.value,
            (definition.options or {}).get("choices"),
            node.config.get("value"),
        )
        if problem:
            raise _bad_setting(node, "value", problem)


async def _check_lead_stages(
    session: AsyncSession, *, org_id: uuid.UUID, graph: WorkflowGraph
) -> None:
    """A Move stage step's stage is in the org's leads pipeline; moving
    to a Lost stage needs a lost reason (the pipeline refuses one
    without)."""
    moves = [node for node in graph.nodes if node.type == _MOVE_STAGE_TYPE]
    if not moves:
        return
    stages = {s.key: s for s in await leads_service.list_lead_stages(session, org_id=org_id)}
    for node in moves:
        stage = stages.get(str(node.config.get("pipeline_stage") or ""))
        if stage is None:
            raise _bad_setting(node, "pipeline_stage", "not found in this organization")
        if stage.is_lost and not node.config.get("lost_reason"):
            raise _bad_setting(node, "lost_reason", f"moving to '{stage.name}' needs a reason")


#: Why a send step's template can't go out, in words.
_SEND_BLOCKERS = {
    "template_unavailable": "the template isn't published or is turned off",
    "template_wrong_channel": "that template is for another channel",
    "template_not_approved": "that WhatsApp template isn't approved by Meta",
    "template_needs_values": (
        "that template has a media header or a button value a workflow can't fill"
    ),
}


async def _check_send_templates(
    session: AsyncSession, *, org_id: uuid.UUID, graph: WorkflowGraph
) -> None:
    """A send step's template can go out on the step's channel (D13,
    :func:`actions.send.send_blocker`) — one query for every send step."""
    picks: list[tuple[GraphNode, str, uuid.UUID]] = []
    for node in graph.nodes:
        channel = SEND_STEP_CHANNELS.get(node.type)
        if channel is None:
            continue
        try:
            template_id = uuid.UUID(str(node.config.get("template_id")))
        except (ValueError, TypeError):
            continue
        picks.append((node, channel, template_id))
    if not picks:
        return
    ids = list({template_id for _, _, template_id in picks})
    rows, _ = await templates_da.list_templates(session, org_id=org_id, ids=ids, limit=len(ids))
    by_id = {template.id: (template, wa_row) for template, wa_row in rows}
    for node, channel, template_id in picks:
        template, wa_row = by_id.get(template_id, (None, None))
        blocker = send_blocker(template, wa_row, channel, node.config.get("variables"))
        if blocker == "template_slot_unmapped":
            raise _bad_setting(node, "variables", "give every {{n}} in the template a value")
        if blocker is not None:
            raise _bad_setting(node, "template_id", _SEND_BLOCKERS.get(blocker, blocker))


_ENROLL_TYPE = "lifecycle.enroll_in_workflow"


def _enroll_targets(nodes: Iterable[dict]) -> set[uuid.UUID]:
    targets: set[uuid.UUID] = set()
    for node in nodes:
        if node.get("type") != _ENROLL_TYPE:
            continue
        try:
            targets.add(uuid.UUID(str((node.get("config") or {}).get("workflow_id"))))
        except (ValueError, TypeError):
            continue
    return targets


def _loop_from(links: dict[uuid.UUID, set[uuid.UUID]], start: uuid.UUID) -> list[uuid.UUID]:
    """A path ``start -> ... -> start`` along enrol links, or ``[]``."""
    stack = [[start, target] for target in links.get(start, ())]
    seen: set[uuid.UUID] = set()
    while stack:
        path = stack.pop()
        if path[-1] == start:
            return path
        if path[-1] in seen:
            continue
        seen.add(path[-1])
        stack.extend([*path, target] for target in links.get(path[-1], ()))
    return []


async def _ensure_no_enroll_loop(
    session: AsyncSession, *, org_id: uuid.UUID, workflow_id: uuid.UUID, graph: WorkflowGraph
) -> None:
    """Refuse a live graph whose "Enroll in workflow" steps would close
    a circle among the org's active workflows. Holds a per-org lock
    until the save commits, so two saves can't each add half a loop."""
    own_targets = _enroll_targets(graph.model_dump()["nodes"])
    if not own_targets:
        return
    await _da.lock_org_enroll_links(session, org_id=org_id)
    active = await _da.list_active_workflow_graphs(session, org_id=org_id)
    links = {wf_id: _enroll_targets(g.get("nodes") or []) for wf_id, _, g in active}
    links[workflow_id] = own_targets
    loop = _loop_from(links, workflow_id)
    if not loop:
        return
    if len(loop) == 2:
        raise InvalidGraph("This workflow enrolls contacts into itself, so it would never end.")
    names = {wf_id: f"'{name}'" for wf_id, name, _ in active}
    names[workflow_id] = "this workflow"
    raise InvalidGraph(
        "Turning this on would make workflows enroll each other in a loop: "
        + " -> ".join(names[wf_id] for wf_id in loop)
    )


async def validate_graph_with_db(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    graph: WorkflowGraph,
    live: bool = False,
    workflow_id: uuid.UUID | None = None,
) -> None:
    """Pure checks in both tiers; in the live tier also the org check
    on every id the graph holds, on custom fields, lead stages and send
    templates and, given the ``workflow_id`` being saved, the
    enrolment-loop check.
    Raises :class:`InvalidGraph` naming what's wrong."""
    validate_graph(graph, live=live)
    if not live:
        return
    refs = _org_refs(graph, live=True)
    if refs:
        foreign = await _foreign_refs(session, org_id=org_id, refs=refs)
        if foreign:
            first = foreign[0]
            raise InvalidGraph(
                f"node '{first.node.id}' ('{first.node.type}') {first.field}: "
                "not found in this organization"
            )
    await _check_custom_fields(session, org_id=org_id, graph=graph)
    await _check_lead_stages(session, org_id=org_id, graph=graph)
    await _check_send_templates(session, org_id=org_id, graph=graph)
    if workflow_id is not None:
        await _ensure_no_enroll_loop(session, org_id=org_id, workflow_id=workflow_id, graph=graph)


def _remove(config: dict, path: ConfigPath) -> None:
    container = config
    for part in path[:-1]:
        container = container[part]
    last = path[-1]
    if isinstance(last, int):
        del container[last]
    else:
        container.pop(last, None)


async def clear_foreign_ids(
    session: AsyncSession, *, org_id: uuid.UUID, graph: WorkflowGraph
) -> tuple[WorkflowGraph, list[ClearedSetting]]:
    """For import: drop every id the graph holds that isn't in
    ``org_id`` — another company's, deleted, or not an id — and say
    which settings were cleared. List entries are removed, single
    settings emptied; the step needs picking again before going live."""
    foreign = await _foreign_refs(session, org_id=org_id, refs=_org_refs(graph, live=False))
    if not foreign:
        return graph, []
    data = graph.model_dump()
    configs = {node["id"]: node["config"] for node in data["nodes"]}
    # Highest list index first, so a removal can't shift a later path.
    for ref in sorted(foreign, key=lambda r: (r.node.id, r.path), reverse=True):
        _remove(configs[ref.node.id], ref.path)
    cleared = [
        ClearedSetting(
            node_id=ref.node.id,
            step=ref.node.label or str(ref.node.config.get("label") or ref.node.type),
            setting=ref.field,
        )
        for ref in foreign
    ]
    return WorkflowGraph.model_validate(data), cleared


__all__ = ["ID_FILTERS", "clear_foreign_ids", "validate_graph_with_db"]
