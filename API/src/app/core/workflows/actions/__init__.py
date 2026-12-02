"""Action registry — the workflow engine's pluggable action layer.

Mirrors :mod:`core.conversations.registry` — a module-level dict
maps an action-type string (e.g. ``"send.email"``,
``"record.update_contact"``, ``"flow.branch_if"``) to a zero-arg
factory that returns the action's handler. Steps 7-11 populate it
with concrete actions (Send / Record / Routing / Tagging / Flow
control).

Registration is side-effect-driven: each action module's
``__init__`` calls :func:`register_action` at import time, so once
the engine imports the module the action is available. Step 4's
engine resolves the handler per node execution via
:func:`resolve`.

Per-process state (one dict per uvicorn / Celery worker). The
pattern matches the conversations channel registry; a future
config-driven rewrite would slot in here without touching the
engine's call sites.

Each type carries an :class:`ActionSpec` — the engine-owned contract
for that step (``tasks/workflow-builder-contract`` D1): an optional
config model (strict at save time, see ``graph.validate_graph``),
whether the step can run today, and the permission a person needs to
put it in a live workflow. ``GET /workflows/action-types`` serves the
same specs to the canvas.

A config field that holds the id of something in the organization is
typed :data:`UserId` / :data:`RoleId` / :data:`WorkflowId` /
:data:`TemplateId` (D4). :func:`iter_org_refs` finds them, so the
live-tier org check and the importer (``workflows.graph_service``)
need no list of which steps hold which ids.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, Literal, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field
from pydantic.fields import FieldInfo


class ActionNotRegistered(Exception):
    """Raised when the engine encounters an unknown action type."""


#: Factory signature — zero-arg callable returning a handler. The
#: handler shape is fixed by Step 4's engine (``async def execute(
#: session, run, node, config) -> StepResult``); we don't typehint
#: it here so Steps 7-11 can register lightweight callables for
#: tests + heavier service-backed handlers in production.
ActionFactory = Callable[[], Any]


class ActionConfig(BaseModel):
    """Base for every step's config model: a key the engine doesn't
    read is rejected at save time instead of silently ignored. Nested
    row models (headers, branches, lines) inherit it too."""

    model_config = ConfigDict(extra="forbid")


class IdKind(StrEnum):
    """What an id in a step's settings points at."""

    user = "user"
    role = "role"
    workflow = "workflow"
    template = "template"
    contact_group = "contact_group"


@dataclass(frozen=True, slots=True)
class OrgRef:
    """Field marker: the value is an id of ``kind`` that must belong to
    the workflow's organization."""

    kind: IdKind


UserId = Annotated[uuid.UUID, OrgRef(IdKind.user)]
RoleId = Annotated[uuid.UUID, OrgRef(IdKind.role)]
WorkflowId = Annotated[uuid.UUID, OrgRef(IdKind.workflow)]
TemplateId = Annotated[uuid.UUID, OrgRef(IdKind.template)]
#: A static contact group (members are added / removed by hand).
ContactGroupId = Annotated[uuid.UUID, OrgRef(IdKind.contact_group)]


#: How the wait editors show a length of time.
WaitUnit = Literal["minutes", "hours", "days"]


class WaitConfig(ActionConfig):
    """Wait (``flow_control.wait`` / the older ``flow.wait``): a
    duration (``delay_seconds``), N days later at a time (``days`` +
    ``at_time``, optionally on ``weekdays``) or until ``until_local``.
    Their limits are checked with the graph (``wait_timing``, check 8).
    ``amount`` / ``unit`` are how the editor shows a duration."""

    mode: Literal["duration", "days_at_time", "until"] = "duration"
    delay_seconds: int | None = None
    amount: int | None = Field(default=None, ge=0)
    unit: WaitUnit | None = None
    days: int | None = None
    at_time: str | None = Field(default=None, max_length=5)
    weekdays: list[Annotated[int, Field(ge=1, le=7)]] | None = Field(default=None, max_length=7)
    until_local: str | None = Field(default=None, max_length=32)


class WaitForEventConfig(ActionConfig):
    """Wait for event (``flow_control.wait_for_event`` / the older
    ``flow.wait_for_event``): hold the run until ``event_type`` happens
    (for this contact, unless ``contact_match`` is off) or
    ``max_wait_seconds`` pass (limits: graph check 8).
    ``max_wait_amount`` / ``max_wait_unit`` are how the editor shows it."""

    event_type: str = Field(min_length=1, max_length=120)
    max_wait_seconds: int | None = None
    max_wait_amount: int | None = Field(default=None, ge=0)
    max_wait_unit: WaitUnit | None = None
    contact_match: bool = True


class NoSettings(ActionConfig):
    """A step with nothing to set (End, Goal marker, lifecycle marks)."""


def _annotation_kind(annotation: Any) -> IdKind | None:
    if get_origin(annotation) is Annotated:
        for meta in get_args(annotation)[1:]:
            if isinstance(meta, OrgRef):
                return meta.kind
    for arg in get_args(annotation):
        kind = _annotation_kind(arg)
        if kind is not None:
            return kind
    return None


def _field_kind(field: FieldInfo) -> IdKind | None:
    for meta in field.metadata:
        if isinstance(meta, OrgRef):
            return meta.kind
    return _annotation_kind(field.annotation)


def _row_models(annotation: Any) -> list[type[BaseModel]]:
    """Every row model an annotation can hold — one, or each member of
    a union (e.g. a role pool | a people pool)."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    models: list[type[BaseModel]] = []
    for arg in get_args(annotation):
        models.extend(m for m in _row_models(arg) if m not in models)
    return models


def _as_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


ConfigPath = tuple[str | int, ...]


@dataclass(frozen=True, slots=True)
class OrgIdRef:
    """One org id held in a step's config, at ``path`` inside it."""

    path: ConfigPath
    kind: IdKind
    value: uuid.UUID

    @property
    def field(self) -> str:
        """``path`` for people: ``rows[0].owner``."""
        text = ""
        for part in self.path:
            text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else part)
        return text


def iter_org_refs(model: type[BaseModel], config: dict[str, Any]) -> Iterator[OrgIdRef]:
    """Every org id in a step's saved ``config`` (raw JSON, so half-built
    drafts work too), found from ``model``'s id-typed fields — single,
    optional or list fields, and nested row models. Values that aren't
    ids are left to the config check."""
    for name, field in model.model_fields.items():
        if name not in config:
            continue
        value = config[name]
        indexed = list(enumerate(value)) if isinstance(value, list) else [(None, value)]
        kind = _field_kind(field)
        rows = _row_models(field.annotation) if kind is None else []
        for index, item in indexed:
            path: ConfigPath = (name,) if index is None else (name, index)
            if kind is not None:
                ident = _as_uuid(item)
                if ident is not None:
                    yield OrgIdRef(path, kind, ident)
            elif rows and isinstance(item, dict):
                seen: set[ConfigPath] = set()
                for row in rows:
                    for ref in iter_org_refs(row, item):
                        if ref.path not in seen:
                            seen.add(ref.path)
                            yield OrgIdRef(path + ref.path, ref.kind, ref.value)


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """The engine's contract for one step type.

    * ``config_model`` — the step's settings; ``None`` while the step
      hasn't been moved onto a model yet.
    * ``available`` / ``unavailable_reason`` — ``False`` for steps that
      can't run yet; a live workflow may not contain them.
    * ``required_permission`` — permission key the person saving or
      activating a live workflow must hold for this step.
    """

    factory: ActionFactory
    config_model: type[BaseModel] | None = None
    available: bool = True
    unavailable_reason: str | None = None
    required_permission: str | None = None


_specs: dict[str, ActionSpec] = {}


def register_action(
    action_type: str,
    factory: ActionFactory,
    *,
    config_model: type[BaseModel] | None = None,
    available: bool = True,
    unavailable_reason: str | None = None,
    required_permission: str | None = None,
) -> None:
    """Register a handler factory (and its contract) for
    ``action_type``. Idempotent — re-registering the same type
    silently overwrites (Steps 7-11's test fixtures rely on this for
    hot-swapping)."""
    _specs[action_type] = ActionSpec(
        factory=factory,
        config_model=config_model,
        available=available,
        unavailable_reason=unavailable_reason,
        required_permission=required_permission,
    )


def unregister_action(action_type: str) -> None:
    """Test helper — drop a previously registered factory. The
    engine never calls this in production."""
    _specs.pop(action_type, None)


def get_spec(action_type: str) -> ActionSpec | None:
    """The registered contract for ``action_type``, or ``None``."""
    return _specs.get(action_type)


def list_specs() -> dict[str, ActionSpec]:
    """Every registered contract, keyed by type, in stable order."""
    return {action_type: _specs[action_type] for action_type in sorted(_specs)}


def resolve(action_type: str) -> Any:
    """Resolve + construct the handler for ``action_type``. Raises
    :class:`ActionNotRegistered` when the type isn't on the
    registry — the engine catches this + records the step run as
    ``errored`` with ``error='unknown_action'``."""
    spec = _specs.get(action_type)
    if spec is None:
        raise ActionNotRegistered(f"no handler registered for action type '{action_type}'")
    return spec.factory()


def is_registered(action_type: str) -> bool:
    """Quick test-helper / introspection check — does the registry
    know this action type?"""
    return action_type in _specs


def list_registered() -> list[str]:
    """Stable-ordered list of registered action types — useful for
    the Step-15 node-editor drawer that surfaces the operator's
    pickable actions."""
    return sorted(_specs.keys())


def _clear_registry_for_tests() -> None:
    """Wipe the registry between test cases so registrations don't
    bleed across runs. NOT exported via ``__all__``. Built-ins are
    NOT auto-restored — tests that need them call
    :func:`_register_builtins` explicitly so the existing Step-1
    test_action_registry.py cases (which count exactly the keys
    they registered) still pass."""
    _specs.clear()


# --- Built-in handlers ----------------------------------------------------


async def _trigger_handler(session, *, run, step_run, node, context):
    """No-op pass-through for trigger nodes. The Step-5 trigger
    subscribers do the actual event-payload extraction during
    ``start_run``; by the time the engine processes the trigger
    node here, it just needs a row in ``tbl_workflow_step_runs``
    + an immediate advance to the next node."""
    from src.app.core.workflows.engine import ActionResult

    return ActionResult()


async def _flow_wait_handler(session, *, run, step_run, node, context):
    """No-op pass-through. The engine's ``_advance`` recognises wait
    nodes by type AFTER the handler returns + parks the run with
    ``next_step_at`` set. Step 11 will refine this to honour
    ``flow.wait_for_event`` semantics + cancel-on-resume conditions;
    for v1 the engine handles the parking inline."""
    from src.app.core.workflows.engine import ActionResult

    return ActionResult()


async def _flow_end_handler(session, *, run, step_run, node, context):
    """No-op terminator. The advance step's "no outbound edges"
    branch turns this into the ``completed`` (or ``goal_reached``)
    run outcome."""
    from src.app.core.workflows.engine import ActionResult

    return ActionResult()


def _register_builtins() -> None:
    """Register the engine's built-in handlers. Called at module
    import + after every ``_clear_registry_for_tests`` so the
    trigger / flow handlers are always available."""
    register_action("trigger", lambda: _trigger_handler)
    register_action("flow.wait", lambda: _flow_wait_handler, config_model=WaitConfig)
    register_action(
        "flow.wait_for_event", lambda: _flow_wait_handler, config_model=WaitForEventConfig
    )
    register_action("flow.end", lambda: _flow_end_handler, config_model=NoSettings)


_register_builtins()


__all__ = [
    "ActionConfig",
    "ActionFactory",
    "ActionNotRegistered",
    "ActionSpec",
    "ConfigPath",
    "ContactGroupId",
    "IdKind",
    "NoSettings",
    "OrgIdRef",
    "OrgRef",
    "RoleId",
    "TemplateId",
    "UserId",
    "WaitConfig",
    "WaitForEventConfig",
    "WorkflowId",
    "get_spec",
    "is_registered",
    "iter_org_refs",
    "list_registered",
    "list_specs",
    "register_action",
    "resolve",
    "unregister_action",
]
