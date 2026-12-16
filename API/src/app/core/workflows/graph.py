"""Graph validator for workflow definitions.

:func:`validate_graph` — pure-Python checks, no DB. Raises
:class:`InvalidGraph` on the FIRST failure with an operator-friendly
``reason``. Save paths call it through
:func:`core.workflows.graph_service.validate_graph_with_db`, which adds
the live-tier org check on every id a step holds.

Two tiers (``tasks/workflow-builder-contract`` D2), chosen by ``live``:

  * **Draft** (``live=False``) — saving a draft / paused workflow.
    Structure is checked; a step type the engine doesn't know (or
    can't run yet) is allowed so a half-built workflow still saves;
    a modelled step's present keys must be known and well-typed, but
    missing required values are fine.
  * **Live** (``live=True``) — activating, or saving a workflow that
    is active. Every step type must be registered and available and
    every modelled config complete; send steps need a template; every
    id belongs to the organization (``graph_service``).

Checks (per the Step-2 spec):

  1. Exactly one node of ``type='trigger'`` (the entry point).
  2. Trigger node carries a non-empty ``config.event_type``; a live
     "Lead tagged" trigger also names at least one tag, and a live
     trigger's event is one something in the CRM publishes
     (``event_catalog.NOT_YET_PUBLISHED`` would never start a run).
  3. Every edge's ``source`` and ``target`` reference existing
     node ids.
  4. No cycles. A wait-for-event step's ``timeout`` exit may loop
     back to an earlier step ("ask again") — the only cycle allowed.
     A ``timeout`` exit leading forward ("no reply → do X") is an
     ordinary edge.
  5. No orphan nodes — every non-trigger node is reachable from
     the trigger by directed traversal.
  6. At most one Goal step — the server derives the workflow's
     ``goal_node_id`` from it (:func:`goal_node_id`).
  7. Branch / switch nodes have at least one outbound edge with a
     non-null label.
  8. Wait steps (both spellings) carry their timing —
     ``delay_seconds`` for a delay, ``max_wait_seconds`` for
     wait-for-event — as a whole number of seconds from 1 minute to
     30 days; a delay Wait in ``days_at_time`` / ``until`` mode is
     checked by :func:`wait_timing.check`. Missing timing fails the
     live tier only; a malformed or out-of-range value fails both.
  9. Every non-trigger node's type is checked against the action
     registry: registered + available (live tier) and its config
     valid for the type's config model (both tiers, see above).
 10. Trigger + branch conditions follow the shared condition AST.

Step-12 compliance pre-flight runs on top of this from the service
layer; it's NOT in this module because compliance is a deployment-
config check, not a graph-shape check.
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from src.app.core.events.conditions import (
    InvalidCondition,
)
from src.app.core.events.conditions import (
    validate as validate_conditions,
)
from src.app.core.events.event_catalog import LEAD_TAGGED, NOT_YET_PUBLISHED
from src.app.core.workflows import wait_timing
from src.app.core.workflows.actions import get_spec
from src.app.core.workflows.constants import (
    DELAY_WAIT_TYPES,
    EVENT_WAIT_TYPES,
    MAX_WAIT_SECONDS,
    MIN_WAIT_SECONDS,
)
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.schemas import WorkflowGraph

# Node-type prefixes the validator special-cases.
_TRIGGER_TYPE = "trigger"
_BRANCH_TYPES = frozenset({"branch.if", "branch.switch"})
# Wait-for-event nodes emit one labelled `timeout` edge. When it
# loops back to a previously-traversed node it is the only allowed
# cycle; when it leads forward it is an ordinary edge
# (:func:`_wait_back_edges`).
_WAIT_BACK_EDGE_LABEL = "timeout"


# Display keys written into ``config`` before builder step 3b (the name is
# now ``GraphNode.label``; the editor flag is screen-only). Built-in graphs
# and workflows saved earlier still carry them — they aren't settings, so
# the config check skips them rather than refusing the step.
_LEGACY_DISPLAY_KEYS = frozenset({"label", "__valid"})


def _config_error(model: type[BaseModel], config: dict[str, Any], *, live: bool) -> str | None:
    """First problem with ``config`` against ``model``, or ``None``.
    The draft tier ignores missing values; unknown keys and wrong
    types fail in both tiers."""
    settings = {k: v for k, v in config.items() if k not in _LEGACY_DISPLAY_KEYS}
    try:
        model.model_validate(settings)
    except ValidationError as exc:
        for err in exc.errors():
            if not live and err["type"] == "missing":
                continue
            where = ".".join(str(part) for part in err["loc"]) or "config"
            return f"{where}: {err['msg']}"
    return None


def _check_wait_timing(node_id: str, config: dict[str, Any], key: str, *, live: bool) -> None:
    """A wait's ``key`` must be a whole number of seconds from 1 minute
    to 30 days. Missing is fine while drafting — the engine runs a
    delay without one as 1 minute — but a live workflow needs it."""
    value = config.get(key)
    if value is None:
        if live:
            raise InvalidGraph(f"wait node '{node_id}' has no duration set ({key})")
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidGraph(f"wait node '{node_id}' {key} must be a whole number of seconds")
    if not MIN_WAIT_SECONDS <= value <= MAX_WAIT_SECONDS:
        raise InvalidGraph(f"wait node '{node_id}' must wait between 1 minute and 30 days")


_GOAL_TYPE = "flow_control.goal"


def _picks_tags(node: Any) -> bool:
    """True when a trigger condition (at any depth) names at least one
    tag — ``tag`` is / is any of a non-empty value."""
    if not isinstance(node, dict):
        return False
    for key in ("all", "any"):
        children = node.get(key)
        if isinstance(children, list):
            return any(_picks_tags(child) for child in children)
    if node.get("path") != "tag":
        return False
    value = node.get("value")
    if node.get("op") == "in":
        return isinstance(value, list) and any(isinstance(v, str) and v for v in value)
    return node.get("op") == "eq" and isinstance(value, str) and bool(value)


def goal_node_id(graph: WorkflowGraph) -> str | None:
    """The id of the graph's Goal step, or ``None`` without one
    (``tasks/workflow-builder-contract`` D10: the server derives the
    workflow's goal on every save; clients never send it). More than
    one Goal step raises :class:`InvalidGraph`."""
    goals = [n.id for n in graph.nodes if n.type == _GOAL_TYPE]
    if len(goals) > 1:
        raise InvalidGraph("A workflow can have only one Goal step.")
    return goals[0] if goals else None


def _wait_back_edges(edges: list[Any]) -> set[str]:
    """Ids of the ``timeout`` edges that loop back: the edge's source
    can be reached again from its target. Those are the only edges
    the cycle check may skip; a timeout edge to a new step is forward."""
    outgoing: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for e in edges:
        outgoing[e.source].append((e.id, e.target))
    back: set[str] = set()
    for e in edges:
        if e.label != _WAIT_BACK_EDGE_LABEL:
            continue
        seen = {e.target}
        stack = [e.target]
        while stack:
            current = stack.pop()
            if current == e.source:
                back.add(e.id)
                break
            for edge_id, target in outgoing[current]:
                if edge_id != e.id and target not in seen:
                    seen.add(target)
                    stack.append(target)
    return back


def validate_graph(graph: WorkflowGraph, *, live: bool = False) -> None:
    """Pure-Python graph validation. Raises
    :class:`InvalidGraph` on the FIRST failed check.

    Pydantic's :class:`WorkflowGraph` already enforced:
      * No duplicate node ids.
      * No duplicate edge ids.
      * Every edge's source + target referenced an existing node.

    This validator layers the semantic rules on top."""
    nodes = list(graph.nodes)
    edges = list(graph.edges)

    if not nodes:
        raise InvalidGraph("workflow.graph must contain at least one node")

    # --- 1. Exactly one trigger node ---------------------------------
    triggers = [n for n in nodes if (n.type or "").startswith(_TRIGGER_TYPE)]
    if len(triggers) == 0:
        raise InvalidGraph("workflow.graph must contain a trigger node")
    if len(triggers) > 1:
        raise InvalidGraph(
            f"workflow.graph must contain exactly one trigger node; found {len(triggers)}"
        )
    trigger = triggers[0]

    # --- 2. Trigger carries an event_type ----------------------------
    event_type = (trigger.config or {}).get("event_type")
    if not isinstance(event_type, str) or not event_type.strip():
        raise InvalidGraph(f"trigger node '{trigger.id}' missing non-empty config.event_type")

    # --- 2b. "Lead tagged" names the tags it starts on (live tier) ----
    if (
        live
        and event_type == LEAD_TAGGED
        and not _picks_tags((trigger.config or {}).get("conditions"))
    ):
        raise InvalidGraph("'Lead tagged' needs at least one tag — add a Tag condition")

    # --- 2c. Something fires the trigger's event (live tier) ----------
    if live and event_type in NOT_YET_PUBLISHED:
        raise InvalidGraph(
            f"nothing in the CRM fires '{event_type}' yet, so this workflow would never "
            "start — pick another trigger"
        )

    # --- 3. Edges reference existing node ids ------------------------
    # (Pydantic already enforced this for source + target; we keep
    #  the check here as a defence-in-depth so the validator is
    #  safe to call against dict-built graphs in tests.)
    node_ids: set[str] = {n.id for n in nodes}
    for e in edges:
        if e.source not in node_ids:
            raise InvalidGraph(f"edge '{e.id}' references unknown source node '{e.source}'")
        if e.target not in node_ids:
            raise InvalidGraph(f"edge '{e.id}' references unknown target node '{e.target}'")

    # --- 4. No cycles (Kahn's algo, skipping wait-back edges) --------
    back_edges = _wait_back_edges(edges)
    adjacency: dict[str, list[str]] = defaultdict(list)
    in_degree: dict[str, int] = {n.id: 0 for n in nodes}
    for e in edges:
        # A wait's timeout exit looping back is the one allowed cycle.
        if e.id in back_edges:
            continue
        adjacency[e.source].append(e.target)
        in_degree[e.target] = in_degree.get(e.target, 0) + 1

    queue = deque([nid for nid, deg in in_degree.items() if deg == 0])
    visited_count = 0
    while queue:
        current = queue.popleft()
        visited_count += 1
        for nxt in adjacency[current]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
    if visited_count != len(nodes):
        raise InvalidGraph(
            "workflow.graph contains a cycle (only wait-for-event timeout edges may back-flow)"
        )

    # --- 5. No orphan nodes ------------------------------------------
    # Directed reachability from the trigger along every edge — a
    # forward timeout exit reaches its step; a back-edge only points
    # at a step that is already reachable.
    forward: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        forward[e.source].append(e.target)
    reachable: set[str] = {trigger.id}
    stack: list[str] = [trigger.id]
    while stack:
        current = stack.pop()
        for nxt in forward[current]:
            if nxt not in reachable:
                reachable.add(nxt)
                stack.append(nxt)
    unreachable = node_ids - reachable
    if unreachable:
        sample = sorted(unreachable)[:3]
        raise InvalidGraph("workflow.graph has unreachable nodes: " + ", ".join(sample))

    # --- 6. At most one Goal step ------------------------------------
    goal_node_id(graph)

    # --- 7. Branch / switch nodes have labelled outbound edges -------
    outbound_by_source: dict[str, list[Any]] = defaultdict(list)
    for e in edges:
        outbound_by_source[e.source].append(e)
    for n in nodes:
        if n.type in _BRANCH_TYPES:
            outbound_labels = {
                str(e.label).strip()
                for e in outbound_by_source.get(n.id, [])
                if e.label is not None and str(e.label).strip() != ""
            }
            if not outbound_labels:
                raise InvalidGraph(
                    f"branch node '{n.id}' must have at least one outbound "
                    "edge with a non-null label"
                )
            # Step 6 — every branch / switch node MUST have an
            # explicit fallback edge so unmatched cases don't
            # silently terminate the run. ``branch.if`` → `else`;
            # ``branch.switch`` → `default`.
            fallback = "default" if n.type == "branch.switch" else "else"
            if fallback not in outbound_labels:
                raise InvalidGraph(
                    f"branch node '{n.id}' (type='{n.type}') must have "
                    f"an outbound edge labelled '{fallback}' as the "
                    "fallback when no branch matches"
                )
            # Every exit must belong to a branch / case (builder step 8):
            # an edge no case can take is a path that never runs.
            arms = (n.config or {}).get("branches")
            exits = {fallback} | {
                str(arm["label"]).strip()
                for arm in (arms if isinstance(arms, list) else [])
                if isinstance(arm, dict) and arm.get("label")
            }
            stray = sorted(outbound_labels - exits)
            if stray:
                raise InvalidGraph(
                    f"branch node '{n.id}' has an exit '{stray[0]}' that none of its "
                    "cases use — remove that connection or add the case"
                )

    # --- 8. Wait timing (both spellings, both tiers) ------------------
    for n in nodes:
        cfg = n.config or {}
        if n.type in DELAY_WAIT_TYPES:
            try:
                if wait_timing.mode_of(cfg) == wait_timing.MODE_DURATION:
                    _check_wait_timing(n.id, cfg, "delay_seconds", live=live)
                else:
                    wait_timing.check(cfg, complete=live, today=datetime.now(UTC).date())
            except wait_timing.InvalidWaitConfig as exc:
                raise InvalidGraph(f"wait node '{n.id}' {exc}") from exc
        elif n.type in EVENT_WAIT_TYPES:
            _check_wait_timing(n.id, cfg, "max_wait_seconds", live=live)

    # --- 9. Every step type against the engine's contract -------------
    for n in nodes:
        if n.type.startswith(_TRIGGER_TYPE):
            continue
        spec = get_spec(n.type)
        if spec is None:
            if live:
                raise InvalidGraph(
                    f"node '{n.id}' references unknown action type "
                    f"'{n.type}' — remove the step or replace it"
                )
            continue
        if live and not spec.available:
            raise InvalidGraph(
                f"node '{n.id}' ('{n.type}') can't run yet"
                + (f": {spec.unavailable_reason}" if spec.unavailable_reason else "")
            )
        if spec.config_model is not None:
            problem = _config_error(spec.config_model, n.config or {}, live=live)
            if problem is not None:
                raise InvalidGraph(f"node '{n.id}' ('{n.type}') {problem}")

    # --- 10. Step 6 — condition AST shape validation -----------------
    # Trigger nodes and branch.if's per-branch conditions run
    # through the shared AST. The validator
    # surfaces operator-friendly reasons at publish time so a
    # malformed condition can't sneak past into the runtime path.
    for n in nodes:
        cfg = n.config or {}
        # Trigger nodes carry conditions directly under config.
        if n.type.startswith(_TRIGGER_TYPE):
            conds = cfg.get("conditions")
            if conds is not None:
                try:
                    validate_conditions(conds)
                except InvalidCondition as exc:
                    raise InvalidGraph(
                        f"trigger node '{n.id}' has invalid conditions: {exc}"
                    ) from exc
        # Branch nodes — validate each branch's conditions.
        if n.type == "branch.if":
            branches = cfg.get("branches") or []
            if not isinstance(branches, list):
                raise InvalidGraph(f"branch node '{n.id}' config.branches must be a list")
            for i, branch in enumerate(branches):
                if not isinstance(branch, dict):
                    raise InvalidGraph(f"branch node '{n.id}' branches[{i}] must be a dict")
                branch_conds = branch.get("conditions")
                if branch_conds is None:
                    # Empty conditions are fine — they always match
                    # (useful for a final catch-all branch).
                    continue
                try:
                    validate_conditions(branch_conds)
                except InvalidCondition as exc:
                    raise InvalidGraph(
                        f"branch node '{n.id}' branches[{i}] has invalid conditions: {exc}"
                    ) from exc


__all__ = ["goal_node_id", "validate_graph"]
