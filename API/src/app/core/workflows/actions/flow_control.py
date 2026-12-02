"""Flow-control action handlers — ``branch.if`` + ``branch.switch``.

Branch handler (:func:`_branch_handler`) walks the node's
``config.branches`` list in order, evaluates each branch's
``conditions`` against the engine's context, and returns the first
matching ``label`` as the :class:`ActionResult.next_edge_label`.
When no branch matches, returns ``"else"`` — every branch node
MUST have an outbound edge with ``label='else'`` (Step 2's graph
validator enforces this).

Switch handler (:func:`_switch_handler`) reads a single value at
``config.path``, then walks ``config.branches`` matching by
equality on ``branch.value``. When nothing matches, returns
``"default"`` — every switch node MUST have an outbound edge with
``label='default'``.

Both handlers are I/O-free — they read from the engine's
``context`` dict (the same shape Step 4 builds: ``contact`` /
``trigger_payload`` / ``run_state``). The Step-2 graph validator
will reject any branch / switch node that doesn't carry the
required ``else`` / ``default`` outbound edge so the operator
gets a clear 422 at publish time instead of a runtime miss.

The remaining flow nodes (``flow.wait``, ``flow.wait_for_event``,
``flow.end``, ``flow.goal``, ``flow.ab_split``) ship in Step 11.
Step 6 only registers the two branch handlers because they're the
minimum needed to validate the condition AST end-to-end.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from src.app.core.events.conditions import evaluate_safe
from src.app.core.workflows.actions import (
    ActionConfig,
    WaitConfig,
    WaitForEventConfig,
    register_action,
)
from src.app.core.workflows.permissions import PERM_WEBHOOKS
from src.app.core.workflows.recipients import UserRef, resolve_user_ref
from src.app.shared.http.safe_request import UnsafeUrl
from src.app.shared.http.safe_request import request as safe_request

logger = logging.getLogger(__name__)


_BRANCH_DEFAULT_LABEL = "else"
_SWITCH_DEFAULT_LABEL = "default"


class _BranchArm(ActionConfig):
    label: str = Field(min_length=1, max_length=64)
    conditions: dict[str, Any]


class BranchIfConfig(ActionConfig):
    """``branch.if`` (``tasks/workflow-builder-contract`` step 7): arms
    checked in order — a label and an engine condition each; when none
    matches the run takes the ``else`` edge."""

    branches: list[_BranchArm] = Field(min_length=1, max_length=20)


class _SwitchCase(ActionConfig):
    label: str = Field(min_length=1, max_length=64)
    value: str | int | float | bool


class BranchSwitchConfig(ActionConfig):
    """``branch.switch`` (``tasks/workflow-builder-contract`` step 8): the
    value at ``path`` picks the first case whose ``value`` equals it;
    each case is an exit named by its ``label``; no match → ``default``."""

    path: str = Field(min_length=1, max_length=200)
    branches: list[_SwitchCase] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _distinct_exits(self) -> BranchSwitchConfig:
        labels = [case.label for case in self.branches]
        if _SWITCH_DEFAULT_LABEL in labels:
            raise ValueError("a case can't be named 'default' — that's the no-match exit")
        if len(set(labels)) != len(labels):
            raise ValueError("two cases have the same exit name")
        return self


class NotifyUserConfig(ActionConfig):
    """``flow_control.notify_user`` (``tasks/workflow-builder-contract``
    step 11): an in-app notification to one person (D12 reference)."""

    recipient: UserRef
    title: str = Field(min_length=1, max_length=200)
    body: str | None = Field(default=None, max_length=2000)


# Recipient names saved before step 11.
_LEGACY_NOTIFY_KINDS = {
    "workflow_owner": "workflow_creator",
    "lead_owner": "lead_owner",
    "specific_user": "user",
}


def _condition_root(context: dict[str, Any]) -> dict[str, Any]:
    """What If/else conditions read: the event payload — the same paths
    as trigger filters (``GET /workflows/condition-fields``) — with the
    run's current contact / lead over their enrolment snapshot. The
    context's own keys (``trigger_payload``, ``run_state``) stay
    reachable for older paths."""
    payload = context.get("trigger_payload") or {}
    root: dict[str, Any] = dict(payload)
    for key, value in context.items():
        if isinstance(value, dict):
            snapshot = payload.get(key)
            root[key] = {**snapshot, **value} if isinstance(snapshot, dict) else value
    return root


async def _branch_handler(
    session,
    *,
    run,
    step_run,
    node: dict[str, Any],
    context: dict[str, Any],
):
    """Walk ``config.branches`` in order; return the first matching
    label. Empty branches list → ``"else"`` immediately."""
    from src.app.core.workflows.engine import ActionResult

    branches = (node.get("config") or {}).get("branches") or []
    root = _condition_root(context)
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        label = branch.get("label")
        conditions = branch.get("conditions") or {}
        if not isinstance(label, str) or not label:
            continue
        if evaluate_safe(conditions, root):
            return ActionResult(next_edge_label=label)

    return ActionResult(next_edge_label=_BRANCH_DEFAULT_LABEL)


async def _switch_handler(
    session,
    *,
    run,
    step_run,
    node: dict[str, Any],
    context: dict[str, Any],
):
    """Read one value — the same paths as If/else, against the run's
    current lead / contact (:func:`_condition_root`) — and match it by
    equality against every ``branches[].value``. Missing path / no
    match falls through to ``"default"``."""
    from src.app.core.events.conditions import _MISSING, _resolve_path
    from src.app.core.workflows.engine import ActionResult

    cfg = node.get("config") or {}
    path = cfg.get("path")
    branches = cfg.get("branches") or []

    if not isinstance(path, str) or not path:
        return ActionResult(next_edge_label=_SWITCH_DEFAULT_LABEL)

    resolved = _resolve_path(_condition_root(context), path)
    if resolved is _MISSING:
        return ActionResult(next_edge_label=_SWITCH_DEFAULT_LABEL)

    for branch in branches:
        if not isinstance(branch, dict):
            continue
        label = branch.get("label")
        target = branch.get("value")
        if isinstance(label, str) and label and resolved == target:
            return ActionResult(next_edge_label=label)

    return ActionResult(next_edge_label=_SWITCH_DEFAULT_LABEL)


# --- Step-11 handlers ----------------------------------------------------


import hashlib  # noqa: E402
import logging  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402

from src.app.core.workflows.constants import MAX_WAIT_SECONDS  # noqa: E402

_logger = logging.getLogger(__name__)


async def _wait_handler(session, *, run, step_run, node, context):
    """No-op pass-through. The engine's ``_advance`` recognises the
    wait node by type AFTER the handler returns + parks the run by
    setting ``next_step_at = now + delay_seconds``. Step-4 ships
    the parking logic; Step-11 just registers the explicit
    ``flow_control.wait`` action type so the validator + the
    action-registry agree the type is valid."""
    from src.app.core.workflows.engine import ActionResult

    return ActionResult()


async def _ab_split_handler(session, *, run, step_run, node, context):
    """Deterministic 50/50 (or weighted) random branch. The split is
    seeded by ``(run.id, node.id)`` so re-running the same node on
    the same run picks the same edge — useful for diagnostics
    reproducibility + makes the A/B-test cohort assignment stable
    across Celery retries."""
    from src.app.core.workflows.engine import ActionResult

    cfg = node.get("config") or {}
    weights_raw = cfg.get("weights")
    # Default 50/50 — two-element list [a_weight, b_weight].
    weights = (
        [int(w) for w in weights_raw]
        if isinstance(weights_raw, (list, tuple)) and len(weights_raw) == 2
        else [50, 50]
    )
    total = max(1, weights[0] + weights[1])

    seed_material = f"{getattr(run, 'id', '')}:{node.get('id', '')}"
    digest = hashlib.sha256(seed_material.encode("utf-8")).digest()
    # First 8 bytes → integer → modulo total. Deterministic +
    # uniformly distributed.
    bucket = int.from_bytes(digest[:8], "big") % total
    label = "a" if bucket < weights[0] else "b"
    return ActionResult(
        next_edge_label=label,
        output={"weights": weights, "bucket": bucket, "label": label},
    )


async def _goal_handler(session, *, run, step_run, node, context):
    """Marker action — returns ``next_edge_label=None`` so the
    engine's ``_advance`` treats the node as terminal. The engine
    checks ``workflow.goal_node_id == executed_node_id`` + sets
    ``run.outcome = goal_reached`` automatically.

    Operators add this node anywhere they want "the funnel made
    it" tracking — Step 19's analytics view will count goal
    completions for conversion-rate math.
    """
    from src.app.core.workflows.engine import ActionResult

    return ActionResult(output={"goal_marker": True})


async def _wait_for_event_handler(session, *, run, step_run, node, context):
    """Park the run + register a wait row in
    ``tbl_workflow_event_waits``. The Step-5 trigger handler
    resumes the run on a matching event; the Step-11 beat sweep
    resumes on timeout.

    Node config:
      * ``event_type``       — the event-type string to wait for.
      * ``max_wait_seconds`` — capped at 30 days by the validator.
      * ``contact_match``    — when True (default), only events
        published for the run's contact_id resume; when False, ANY
        event of the type resumes (org-wide events).
    """
    from src.app.core.workflows import data_access as _wf_da
    from src.app.core.workflows.engine import ActionResult
    from src.app.core.workflows.models import (
        WorkflowEventWait,
        WorkflowRunStatus,
    )

    cfg = node.get("config") or {}
    event_type = cfg.get("event_type")
    if not isinstance(event_type, str) or not event_type:
        return ActionResult(
            skip_reason="validation_failed",
            output={"skip_reason": "missing_event_type"},
        )

    max_wait = cfg.get("max_wait_seconds", 24 * 60 * 60)
    if not isinstance(max_wait, (int, float)) or max_wait <= 0:
        return ActionResult(
            skip_reason="validation_failed",
            output={"skip_reason": "invalid_max_wait_seconds"},
        )
    max_wait = min(int(max_wait), MAX_WAIT_SECONDS)

    contact_match = bool(cfg.get("contact_match", True))
    wait_contact_id = getattr(run, "contact_id", None) if contact_match else None

    expires_at = datetime.now(UTC) + timedelta(seconds=max_wait)

    wait = WorkflowEventWait(
        org_id=run.org_id,
        run_id=run.id,
        node_id=node.get("id"),
        event_type=event_type,
        contact_id=wait_contact_id,
        expires_at=expires_at,
    )
    _wf_da.insert_event_wait(session, wait)

    # Park the run — the engine's normal _advance path would
    # follow an outbound edge, but here we want to pause until
    # something external resumes us. Set next_step_at to the
    # timeout so the beat sweep + the engine's existing pending
    # sweep both see this row.
    run.status = WorkflowRunStatus.pending
    run.next_step_at = expires_at
    await session.commit()

    # The engine's _advance will see status='pending' on a wait-type
    # node + skip the re-enqueue. We return a noop ActionResult; the
    # engine's caller path checks the node's type and parks
    # accordingly. The output carries the wait_id so the run-history
    # drawer can show "waiting on event_type X until …".
    return ActionResult(
        output={
            "wait_id": str(wait.id),
            "event_type": event_type,
            "expires_at": expires_at.isoformat(),
            "contact_match": contact_match,
        }
    )


_DEFAULT_WEBHOOK_STATUSES: tuple[int, ...] = (200, 201, 202, 204)
# Routing / framing headers a node may not set: they would let a
# workflow author re-target or smuggle the request.
_FORBIDDEN_WEBHOOK_HEADERS: frozenset[str] = frozenset(
    {"host", "content-length", "transfer-encoding", "connection"}
)


#: An RFC 9110 header-name token.
_HEADER_NAME = r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$"

WEBHOOK_TYPE = "flow_control.call_webhook"


class WebhookHeader(ActionConfig):
    """One request header. Its ``value`` is hidden from people without
    the webhook permission and left out of exports and clones (D15)."""

    name: str = Field(min_length=1, max_length=64, pattern=_HEADER_NAME)
    value: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _safe_to_send(self) -> WebhookHeader:
        lowered = self.name.lower()
        if lowered in _FORBIDDEN_WEBHOOK_HEADERS or lowered.startswith("proxy-"):
            raise ValueError(f"the {self.name} header can't be set")
        if "\r" in self.value or "\n" in self.value:
            raise ValueError("a header value can't hold a line break")
        return self


class CallWebhookConfig(ActionConfig):
    """``flow_control.call_webhook`` (D15): POST ``body_template``
    (``{{variables}}`` filled in) to an https ``url``; a reply outside
    ``expected_status_codes`` skips the step, or fails the run with
    ``on_failure='error'``. Saving one needs ``workflows.webhooks``."""

    url: str = Field(min_length=9, max_length=2000, pattern=r"^https://\S+$")
    method: Literal["POST"] = "POST"
    body_template: str | None = Field(default=None, max_length=20_000)
    headers: list[WebhookHeader] = Field(default_factory=list, max_length=20)
    expected_status_codes: list[Annotated[int, Field(ge=100, le=599)]] = Field(
        default_factory=lambda: list(_DEFAULT_WEBHOOK_STATUSES), min_length=1, max_length=20
    )
    on_failure: Literal["skip", "error"] = "skip"

    @model_validator(mode="after")
    def _each_header_once(self) -> CallWebhookConfig:
        names = [header.name.lower() for header in self.headers]
        if len(names) != len(set(names)):
            raise ValueError("each header can be set once")
        return self


class ABSplitConfig(ActionConfig):
    """A/B split: the share of runs sent down ``a`` and ``b`` (adds up
    to 100)."""

    weights: list[Annotated[int, Field(ge=0, le=100)]] = Field(
        default_factory=lambda: [50, 50], min_length=2, max_length=2
    )

    @model_validator(mode="after")
    def _adds_up(self) -> ABSplitConfig:
        if sum(self.weights) != 100:
            raise ValueError("the two shares must add up to 100")
        return self


class GoalConfig(ActionConfig):
    """Goal: a run that reaches it counts as converted; ``name`` is what
    the goal is called in reports."""

    name: str | None = Field(default=None, max_length=120)


def has_webhook(graph: dict[str, Any]) -> bool:
    """``graph`` (saved JSON) has a Call webhook step."""
    return any(node.get("type") == WEBHOOK_TYPE for node in graph.get("nodes") or [])


def hide_webhook_secrets(graph: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``graph`` whose webhook steps hold no URL and no header
    values (D15) — what people without the webhook permission see, and
    what an export or a clone carries. Header names stay, so the step
    still shows what it sends; the missing values keep it a draft until
    someone with the permission fills them in."""
    nodes: list[dict[str, Any]] = []
    for node in graph.get("nodes") or []:
        if node.get("type") == WEBHOOK_TYPE:
            config = {k: v for k, v in (node.get("config") or {}).items() if k != "url"}
            headers = config.pop("headers", None)
            if isinstance(headers, list):
                config["headers"] = [
                    {"name": row.get("name")} for row in headers if isinstance(row, dict)
                ]
            node = {**node, "config": config}
        nodes.append(node)
    return {**graph, "nodes": nodes}


def _clean_webhook_headers(raw: Any) -> dict[str, str] | None:
    """The node's static headers — ``[{name, value}]`` rows, or the
    ``{name: value}`` map saved before builder step 15 — or ``None``
    when they can't be sent safely: not strings, a routing / framing /
    ``Proxy-*`` header, or CR / LF anywhere (header injection)."""
    if isinstance(raw, list):
        pairs = [
            (row.get("name"), row.get("value")) if isinstance(row, dict) else (None, None)
            for row in raw
        ]
    elif isinstance(raw, dict):
        pairs = list(raw.items())
    else:
        return None
    cleaned: dict[str, str] = {}
    for name, value in pairs:
        if not isinstance(name, str) or not isinstance(value, str):
            return None
        lowered = name.strip().lower()
        if (
            not lowered
            or lowered in _FORBIDDEN_WEBHOOK_HEADERS
            or lowered.startswith("proxy-")
            or any(ch in name or ch in value for ch in "\r\n")
        ):
            return None
        cleaned[name.strip()] = value
    return cleaned


async def _call_webhook_handler(session, *, run, step_run, node, context):
    """POST a rendered body to an external URL. Per-config behaviour
    on failure: ``on_failure='skip'`` (default) yields a
    ``skip_reason='webhook_failed'``; ``on_failure='error'`` raises
    so the engine's outer except marks the run errored.

    The request goes through ``shared.http.safe_request``: a target that
    resolves to a private / loopback / link-local / reserved address, or
    redirects to one, is refused before any I/O reaches it. Only the
    reply's status code is kept — never its body, so run history can't
    be used to read an internal service.

    Config keys:
      * ``url``                — https-only target.
      * ``method``             — defaults to ``POST`` (only POST
                                supported in v1).
      * ``body_template``      — string passed through
                                ``templates.variables.resolve``.
      * ``headers``            — ``[{name, value}]`` static request
                                headers.
      * ``expected_status_codes`` — list of integer statuses
                                considered success (defaults to
                                ``[200, 201, 202, 204]``).
      * ``on_failure``         — ``"skip"`` (default) or ``"error"``.
    """
    from src.app.core.workflows.engine import ActionResult

    cfg = node.get("config") or {}
    url = cfg.get("url")
    method = (cfg.get("method") or "POST").upper()
    raw_expected = cfg.get("expected_status_codes")
    expected = (
        [code for code in raw_expected if isinstance(code, int)]
        if isinstance(raw_expected, list)
        else []
    ) or list(_DEFAULT_WEBHOOK_STATUSES)
    on_failure = cfg.get("on_failure", "skip")
    body_template = cfg.get("body_template") or ""
    headers = _clean_webhook_headers(cfg.get("headers") or {})

    if not isinstance(url, str) or not url.startswith("https://"):
        return ActionResult(
            skip_reason="validation_failed",
            output={"skip_reason": "invalid_webhook_url"},
        )
    if method != "POST":
        return ActionResult(
            skip_reason="validation_failed",
            output={"skip_reason": "only_POST_supported"},
        )
    if headers is None:
        return ActionResult(
            skip_reason="validation_failed",
            output={"skip_reason": "invalid_headers"},
        )

    # Render the body against the engine context.
    from src.app.core.templates.variables import resolve as render_resolve

    rendered_body = (
        render_resolve(body_template, context)
        if isinstance(body_template, str)
        else str(body_template)
    )

    request_headers = dict(headers)
    request_headers.setdefault("Content-Type", "application/json")
    request_headers.setdefault("X-Idempotency-Key", str(getattr(step_run, "id", "")) or "")

    try:
        response = await safe_request(
            method="POST",
            url=url,
            headers=request_headers,
            content=rendered_body,
            timeout_seconds=15.0,
            # Only the status is kept, and a redirect would re-send the
            # body + headers to another origin: neither is followed nor read.
            max_response_bytes=0,
            follow_redirects=False,
        )
    except UnsafeUrl:
        return ActionResult(
            skip_reason="validation_failed",
            output={"skip_reason": "unsafe_webhook_url"},
        )
    except Exception as exc:
        if on_failure == "error":
            raise
        return ActionResult(
            skip_reason="webhook_failed",
            output={"skip_reason": "request_error", "error": type(exc).__name__},
        )

    if response.status_code not in expected:
        if on_failure == "error":
            raise RuntimeError(f"webhook returned {response.status_code}")
        return ActionResult(
            skip_reason="webhook_failed",
            output={"skip_reason": f"unexpected_status:{response.status_code}"},
        )

    return ActionResult(output={"webhook_status": response.status_code})


async def _notify_user_handler(session, *, run, step_run, node, context):
    """Send an in-app notification via ``core.notifications.service``
    to the person ``config.recipient`` names (:class:`NotifyUserConfig`;
    resolved live, active members only). Recipient names saved before
    step 11 (``"workflow_owner"`` / ``"lead_owner"`` /
    ``"specific_user"`` + ``user_id``) still resolve."""
    from src.app.core.workflows.engine import ActionResult

    cfg = node.get("config") or {}
    title_template = cfg.get("title") or "Workflow notification"
    body_template = cfg.get("body") or ""
    notif_type = cfg.get("type", "workflow.notify_user")

    ref = cfg.get("recipient", "workflow_owner")
    if isinstance(ref, str):
        ref = {"kind": _LEGACY_NOTIFY_KINDS.get(ref), "user_id": cfg.get("user_id")}
    target_user_id, reason = await resolve_user_ref(session, run=run, ref=ref, context=context)
    if target_user_id is None:
        return ActionResult(skip_reason="target_not_found", output={"skip_reason": reason})

    from src.app.core.templates.variables import resolve as render_resolve

    title = render_resolve(title_template, context)
    body = render_resolve(body_template, context) if body_template else None

    try:
        from src.app.core.notifications import service as notifications_service

        await notifications_service.notify(
            org_id=run.org_id,
            user_id=target_user_id,
            type=notif_type,
            title=title or "Workflow notification",
            body=body,
            payload={"run_id": str(run.id), "node_id": node.get("id")},
        )
    except Exception as exc:
        _logger.warning(
            "workflows.flow_control.notify_user failed run=%s error=%s",
            run.id,
            exc,
        )
        return ActionResult(
            skip_reason="channel_error",
            output={"skip_reason": "notify_failed", "error": str(exc)},
        )

    return ActionResult(output={"notified_user_id": str(target_user_id), "title": title})


async def _log_internal_note_handler(session, *, run, step_run, node, context):
    """Internal-only timeline note — same path as ``record.create_note``
    but with ``is_internal=True`` flagged in the payload so the
    contact-detail timeline can hide it from "shared with customer"
    views. Defers to ``activities.service.log`` (which carries the
    flag through via ``payload``)."""
    from src.app.core.activities.models import ActivityType
    from src.app.core.workflows.engine import ActionResult

    cfg = node.get("config") or {}
    contact_id = getattr(run, "contact_id", None)
    if contact_id is None:
        return ActionResult(
            skip_reason="target_not_found",
            output={"skip_reason": "no_contact_id"},
        )

    from src.app.core.templates.variables import resolve as render_resolve

    body = render_resolve(cfg.get("body") or "", context)
    if not isinstance(body, str) or not body.strip():
        return ActionResult(
            skip_reason="validation_failed",
            output={"skip_reason": "missing_body"},
        )

    try:
        from src.app.core import activities

        await activities.log(
            entity_type="contact",
            entity_id=contact_id,
            type=ActivityType.note,
            payload={"text": body.strip(), "is_internal": True},
            org_id=run.org_id,
        )
    except Exception as exc:
        return ActionResult(
            skip_reason="validation_failed",
            output={"skip_reason": "activity_log_failed", "error": str(exc)},
        )

    return ActionResult(output={"contact_id": str(contact_id), "is_internal": True})


def register() -> None:
    """Register the two Step-6 branch handlers + the seven Step-11
    flow-control handlers. Imported at workflows package init so
    the registry knows about them before any engine dispatch."""
    # Step 6 — branch + switch.
    register_action("branch.if", lambda: _branch_handler, config_model=BranchIfConfig)
    register_action("branch.switch", lambda: _switch_handler, config_model=BranchSwitchConfig)
    # Step 11 — wait / a-b / goal / wait-for-event / webhook /
    # notify / internal-note.
    register_action("flow_control.wait", lambda: _wait_handler, config_model=WaitConfig)
    register_action("flow_control.ab_split", lambda: _ab_split_handler, config_model=ABSplitConfig)
    register_action("flow_control.goal", lambda: _goal_handler, config_model=GoalConfig)
    register_action(
        "flow_control.wait_for_event",
        lambda: _wait_for_event_handler,
        config_model=WaitForEventConfig,
    )
    register_action(
        WEBHOOK_TYPE,
        lambda: _call_webhook_handler,
        config_model=CallWebhookConfig,
        required_permission=PERM_WEBHOOKS,
    )
    register_action(
        "flow_control.notify_user", lambda: _notify_user_handler, config_model=NotifyUserConfig
    )
    register_action(
        "flow_control.log_internal_note",
        lambda: _log_internal_note_handler,
        available=False,
        unavailable_reason="Use “Create note” instead.",
    )


# Side-effect registration on import so the engine resolves
# branch.* / flow_control.* nodes without any extra wiring.
register()


__all__ = ["WEBHOOK_TYPE", "has_webhook", "hide_webhook_secrets", "register"]
