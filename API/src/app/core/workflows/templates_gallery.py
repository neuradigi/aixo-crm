"""Gallery of default workflow templates the operator can clone from.

The same entries seed into every new org as drafts
(:mod:`core.workflows.seeds`). Exposed through :func:`list_gallery` for
``GET /workflows/gallery`` and :func:`clone_from_gallery` for
``POST .../clone``.

``graph_preview`` mirrors the ``tbl_workflows.graph`` shape so the preview
modal can reuse the canvas read-only. The four ready-made sequences
(``sequence_seeds``) clone and seed with the org's own seeded email
templates, so they can go live in one click; other entries clone with
their send steps' ``template_id`` removed for the operator to pick.

Furniture / pack-shipped workflows (Layer 2) will register additional
gallery entries via ``pack.yaml``.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.workflows import sequence_seeds as _sequences
from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.exceptions import DuplicateWorkflowName
from src.app.core.workflows.models import Workflow
from src.app.core.workflows.schemas import (
    WorkflowCreate,
    WorkflowGraph,
)

# Categories the frontend tabs render. Keep stable string keys; the
# UI maps them to display labels + Lucide icons.
CATEGORY_SALES = "Sales"
CATEGORY_INTERNAL = "Internal"


@dataclass(frozen=True, slots=True)
class GalleryTemplate:
    """One gallery entry.

    ``id`` is a stable string identifier (used in the URL of the
    clone endpoint). ``graph_preview`` is the same dict shape as
    ``tbl_workflows.graph`` so the canvas can render it directly. The
    clone path strips template_id references before persisting.

    Every entry installs into a new org as a ``draft`` the operator
    turns on deliberately — nothing here starts running on its own
    (``tasks/workflow-safety`` step 3).
    """

    id: str
    name: str
    description: str
    category: str
    channels: list[str]
    goal_node_label: str
    est_setup_time_minutes: int
    est_completion_rate_pct: int
    screenshot_url: str | None
    graph_preview: dict[str, Any] = field(default_factory=dict)
    is_marketing: bool = True
    re_enrollment_rule: str = "once"
    stop_rules: tuple[str, ...] = ()


# --- Placeholder graph factory ------------------------------------------


def _placeholder_graph(
    *,
    trigger_event_type: str,
    send_actions: list[tuple[str, str]],
    goal_label: str,
) -> dict[str, Any]:
    """Build a minimal trigger → send-action(s) → goal graph.

    ``send_actions`` is a list of ``(node_type, label)`` pairs — each
    becomes a send node. Step 20 will replace this with real graphs;
    for Step 16 the placeholder is enough for the preview canvas.
    """
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    trigger_id = f"t-{uuid.uuid4().hex[:8]}"
    nodes.append(
        {
            "id": trigger_id,
            "type": "trigger",
            "position": {"x": 240, "y": 80},
            "config": {
                "label": "Trigger",
                "event_type": trigger_event_type,
                "re_enrollment_rule": "once",
                "conditions": None,
            },
        }
    )

    previous = trigger_id
    for idx, (node_type, label) in enumerate(send_actions):
        node_id = f"a-{uuid.uuid4().hex[:8]}"
        nodes.append(
            {
                "id": node_id,
                "type": node_type,
                "position": {"x": 240, "y": 200 + idx * 140},
                "config": {
                    "label": label,
                    # template_id intentionally absent — clone path
                    # leaves it null so the operator picks per node.
                },
            }
        )
        edges.append(
            {
                "id": f"e-{uuid.uuid4().hex[:8]}",
                "source": previous,
                "target": node_id,
                "label": None,
            }
        )
        previous = node_id

    goal_id = f"g-{uuid.uuid4().hex[:8]}"
    nodes.append(
        {
            "id": goal_id,
            "type": "flow_control.goal",
            "position": {"x": 240, "y": 200 + len(send_actions) * 140},
            "config": {"label": goal_label, "name": goal_label},
        }
    )
    edges.append(
        {
            "id": f"e-{uuid.uuid4().hex[:8]}",
            "source": previous,
            "target": goal_id,
            "label": None,
        }
    )
    return {"nodes": nodes, "edges": edges, "goal_node_id": goal_id}


# --- Step 21: Lead Auto-Triage graph (the system-default day-one
# safety net). Matches the Salesforce / HubSpot / Zoho default-
# assignment pattern: every new lead gets a route + stamp + notify +
# follow-up task, with a Slack alert on the hot path. Internal-only —
# no contact-facing sends. -------------------------------------------


def _lead_auto_triage_graph() -> dict[str, Any]:
    """Build the 10-node Lead Auto-Triage graph.

    Layout (top-to-bottom, two branch.switch nodes drive the source +
    score paths, all paths converge on the routing node):

        trigger(lead.created)
          → branch.switch by lead.source     # tag with priority + source
              ↓ (default arm)
          → branch.switch by score band      # senior pool vs sales pool
              ↓ (chosen arm sets pool var, default = "sales")
          → routing.round_robin
          → record.update_lead_field
          → record.update_contact_field
          → tagging.add_tag
          → flow_control.notify_user
          → record.create_task
          → flow_control.goal "Lead triaged"

    Slack alert for hot leads is wired off the score-branch's "hot"
    arm with its own goal.
    """
    trigger_id = "lead-triage-trigger"
    source_branch_id = "lead-triage-source-branch"
    score_branch_id = "lead-triage-score-branch"
    route_id = "lead-triage-route"
    stamp_lead_id = "lead-triage-stamp-lead"
    stamp_contact_id = "lead-triage-stamp-contact"
    tag_id = "lead-triage-tag"
    notify_id = "lead-triage-notify"
    task_id = "lead-triage-task"
    goal_id = "lead-triage-goal"
    slack_id = "lead-triage-slack-hot"
    slack_goal_id = "lead-triage-slack-goal"

    nodes: list[dict[str, Any]] = [
        {
            "id": trigger_id,
            "type": "trigger",
            "position": {"x": 360, "y": 40},
            "config": {
                "label": "New lead created",
                "event_type": "lead.created",
                "re_enrollment_rule": "once",
                "conditions": None,
            },
        },
        {
            "id": source_branch_id,
            "type": "branch.switch",
            "position": {"x": 360, "y": 180},
            "config": {
                "label": "By source",
                "path": "lead.source",
                "branches": [
                    {"label": "paid_ad", "value": "paid_ad"},
                    {"label": "web_form", "value": "web_form"},
                    {"label": "import", "value": "import"},
                    {"label": "manual", "value": "manual"},
                ],
            },
        },
        {
            "id": score_branch_id,
            "type": "branch.switch",
            "position": {"x": 360, "y": 340},
            "config": {
                "label": "By score band",
                "path": "lead.score_band",
                "branches": [
                    {"label": "hot", "value": "hot"},
                    {"label": "warm", "value": "warm"},
                ],
            },
        },
        {
            "id": route_id,
            "type": "routing.round_robin",
            "position": {"x": 360, "y": 500},
            "config": {
                "label": "Round-robin assign",
                "role": "Sales",
                "fallback_role": "Owner",
            },
        },
        {
            "id": stamp_lead_id,
            "type": "record.update_lead_field",
            "position": {"x": 360, "y": 640},
            "config": {
                "label": "Stamp lead",
                "fields": {
                    "status": "new",
                    "assigned_to_id": "{{routing.assignee_id}}",
                    "first_touch_at": "{{now}}",
                },
            },
        },
        {
            "id": stamp_contact_id,
            "type": "record.update_contact_field",
            "position": {"x": 360, "y": 780},
            "config": {
                "label": "Sync contact owner",
                "fields": {
                    "assigned_to_id": "{{routing.assignee_id}}",
                },
            },
        },
        {
            "id": tag_id,
            "type": "tagging.add_tag",
            "position": {"x": 360, "y": 920},
            "config": {
                "label": "Tag priority + source",
                "tags": ["{{lead.source}}", "auto-triaged"],
            },
        },
        {
            "id": notify_id,
            "type": "flow_control.notify_user",
            "position": {"x": 360, "y": 1060},
            "config": {
                "label": "Notify assignee",
                "user_id": "{{routing.assignee_id}}",
                "title": "New lead assigned to you",
                "body": ("{{lead.full_name}} from {{lead.source}} (score {{lead.score}})"),
                "channels": ["in_app", "email", "push"],
            },
        },
        {
            "id": task_id,
            "type": "record.create_task",
            "position": {"x": 360, "y": 1200},
            "config": {
                "label": "Follow-up task",
                "title": "Follow up with {{lead.full_name}}",
                "description": (
                    "Lead from {{lead.source}}, score {{lead.score}}. "
                    "Contact: {{contact.email}} / {{contact.phone}}"
                ),
                "assigned_to_id": "{{routing.assignee_id}}",
                "due_in_hours": 24,
                "priority": "normal",
            },
        },
        {
            "id": goal_id,
            "type": "flow_control.goal",
            "position": {"x": 360, "y": 1340},
            "config": {
                "label": "Lead triaged",
                "name": "Lead triaged + assigned",
            },
        },
        {
            "id": slack_id,
            "type": "send.slack",
            "position": {"x": 640, "y": 500},
            "config": {
                "label": "Slack #sales-hot-leads",
                "channel": "#sales-hot-leads",
                "message": (
                    ":fire: Hot lead {{lead.full_name}} "
                    "(score {{lead.score}}) — assigned to "
                    "{{routing.assignee_name}}"
                ),
            },
        },
        {
            "id": slack_goal_id,
            "type": "flow_control.goal",
            "position": {"x": 640, "y": 640},
            "config": {
                "label": "Hot lead alert sent",
                "name": "Hot lead Slack alert",
            },
        },
    ]

    edges: list[dict[str, Any]] = [
        # Trigger → source branch
        {"id": "e-1", "source": trigger_id, "target": source_branch_id, "label": None},
        # Source branch (every arm) → score branch
        {"id": "e-2a", "source": source_branch_id, "target": score_branch_id, "label": "paid_ad"},
        {"id": "e-2b", "source": source_branch_id, "target": score_branch_id, "label": "web_form"},
        {"id": "e-2c", "source": source_branch_id, "target": score_branch_id, "label": "import"},
        {"id": "e-2d", "source": source_branch_id, "target": score_branch_id, "label": "manual"},
        {"id": "e-2e", "source": source_branch_id, "target": score_branch_id, "label": "default"},
        # Score branch → main path (warm / default) + Slack on hot
        {"id": "e-3a", "source": score_branch_id, "target": route_id, "label": "warm"},
        {"id": "e-3b", "source": score_branch_id, "target": route_id, "label": "default"},
        {"id": "e-3c", "source": score_branch_id, "target": slack_id, "label": "hot"},
        # Slack → its own goal (hot path still falls through to main
        # via a second edge so the lead also gets the standard assign)
        {"id": "e-4", "source": slack_id, "target": route_id, "label": None},
        {"id": "e-4b", "source": slack_id, "target": slack_goal_id, "label": None},
        # Main flow
        {"id": "e-5", "source": route_id, "target": stamp_lead_id, "label": None},
        {"id": "e-6", "source": stamp_lead_id, "target": stamp_contact_id, "label": None},
        {"id": "e-7", "source": stamp_contact_id, "target": tag_id, "label": None},
        {"id": "e-8", "source": tag_id, "target": notify_id, "label": None},
        {"id": "e-9", "source": notify_id, "target": task_id, "label": None},
        {"id": "e-10", "source": task_id, "target": goal_id, "label": None},
    ]

    return {"nodes": nodes, "edges": edges, "goal_node_id": goal_id}


# --- Catalogue ------------------------------------------------------------
#
# workflow-sequences Step 11: the four ready-made sequences come from
# ``sequence_seeds`` (real waits, email templates by seed key, stop rules).
# Entries whose trigger never fires or that duplicated another were
# removed: Quote Follow-Up / Thank-You (no quotes module), Walk-In
# Follow-Up (event never published), Birthday (preset covers it),
# Re-engagement, Repeat Purchase, Feedback + Review (merged into
# Welcome), Team Onboarding, Daily Digest.


def _sequence_entry(seq: _sequences.SequenceSeed) -> GalleryTemplate:
    graph, goal_node_id = _sequences.build_graph(seq, {})
    return GalleryTemplate(
        id=seq.gallery_id,
        name=seq.name,
        description=seq.description,
        category=seq.category,
        channels=["email"],
        goal_node_label=seq.goal_label,
        est_setup_time_minutes=2,
        est_completion_rate_pct=0,
        screenshot_url=None,
        graph_preview={**graph, "goal_node_id": goal_node_id},
        is_marketing=seq.is_marketing,
        re_enrollment_rule=seq.re_enrollment_rule,
        stop_rules=seq.stop_rules,
    )


CATALOG: tuple[GalleryTemplate, ...] = (
    GalleryTemplate(
        # Step 21 — renamed from "New Lead Welcome + Auto-Assign" +
        # rebuilt as the full 10-node intake graph. Internal-only
        # (round-robin assign + stamp + notify + follow-up task +
        # Slack on hot path) — no contact-facing email send.
        id="lead.auto_triage",
        name="New Lead Auto-Triage",
        description=(
            "Round-robin assign every new lead to a sales rep, stamp "
            "the status, notify the assignee, create a follow-up task, "
            "and ping #sales-hot-leads on high-score arrivals."
        ),
        category=CATEGORY_SALES,
        channels=["internal", "slack"],
        goal_node_label="Lead triaged",
        est_setup_time_minutes=0,
        est_completion_rate_pct=98,
        screenshot_url=None,
        graph_preview=_lead_auto_triage_graph(),
        is_marketing=False,
    ),
    *(_sequence_entry(seq) for seq in _sequences.SEQUENCES),
    GalleryTemplate(
        # Step 21 — flagged as auto-active system default. Internal-
        # only (Slack send to a channel — no contact-facing message).
        id="internal.deal_won_alert",
        name="Deal Won Alert (Slack)",
        description="Internal Slack ping to #sales-wins when a lead converts.",
        category=CATEGORY_INTERNAL,
        channels=["slack"],
        goal_node_label="Alert sent",
        est_setup_time_minutes=0,
        est_completion_rate_pct=100,
        screenshot_url=None,
        graph_preview=_placeholder_graph(
            trigger_event_type="lead.converted",
            send_actions=[("send.slack", "Deal won 🎉")],
            goal_label="Alert sent",
        ),
        is_marketing=False,
    ),
)


# --- Public API ---------------------------------------------------------


def list_gallery() -> list[dict[str, Any]]:
    """Catalog dump for ``GET /workflows/gallery``. Org-agnostic — every
    org sees the same list. Returns plain dicts so the router can
    project directly into the response model.
    """
    return [asdict(entry) for entry in CATALOG]


def get_template(template_id: str) -> GalleryTemplate | None:
    """Resolve a template by id. ``None`` when the id is unknown."""
    for entry in CATALOG:
        if entry.id == template_id:
            return entry
    return None


def _strip_send_template_ids(graph: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``graph`` with every send-action node's
    ``template_id`` removed (so the cloned workflow lands invalid
    until the operator picks a real template per the Step-15 editor's
    validation markers).
    """
    nodes = list(graph.get("nodes") or [])
    new_nodes: list[dict[str, Any]] = []
    for node in nodes:
        node_type = str(node.get("type") or "")
        if node_type.startswith("send.") or node_type.startswith("record.create_"):
            new_config = dict(node.get("config") or {})
            new_config.pop("template_id", None)
            new_config["__valid"] = False
            new_nodes.append({**node, "config": new_config})
        else:
            new_nodes.append(node)
    return {
        "nodes": new_nodes,
        "edges": list(graph.get("edges") or []),
    }


def _next_unique_name(base: str, existing_names: set[str]) -> str:
    """Append `(2)`, `(3)`, ... until the name isn't taken. Mirrors
    the templates-library clone naming convention from
    ``tasks/template-library/step-5-clone-from-default.md``.
    """
    if base not in existing_names:
        return base
    n = 2
    while True:
        candidate = f"{base} ({n})"
        if candidate not in existing_names:
            return candidate
        n += 1


async def clone_from_gallery(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    template_id: str,
    name: str | None = None,
    folder_id: uuid.UUID | None = None,
) -> Workflow:
    """Clone a gallery template into the org's library.

    Strips ``template_id`` from every send-action node (operator picks
    at clone time per the spec). Falls back to ``"Copy of <name>"``
    when no name is supplied. Auto-uniqifies the name with ``(2)``,
    ``(3)``, ... suffixes if the chosen name clashes — surfaces a
    409 only when the operator explicitly supplied a duplicate name.

    Raises :class:`KeyError` (caller maps to 404) when ``template_id``
    is unknown.
    """
    entry = get_template(template_id)
    if entry is None:
        raise KeyError(template_id)

    base_name = (name or f"Copy of {entry.name}").strip()

    # Auto-uniqify only when the operator didn't pick the name
    # themselves. When they did, a duplicate is a real 409.
    if name is None or name.strip() == "":
        existing = await _existing_names_in_org(session, org_id=org_id)
        base_name = _next_unique_name(base_name, existing)

    seq = _sequences.SEQUENCES_BY_GALLERY_ID.get(entry.id)
    if seq is not None:
        # Ready-made sequence: use (seeding if missing) the org's own
        # templates for it, found by seed key.
        from src.app.core.workflows.seeds import seed_sequence_templates

        template_ids = await seed_sequence_templates(session, org_id=org_id, user_id=user_id)
        graph_dict, goal_node_id = _sequences.build_graph(seq, template_ids)
    else:
        graph_dict = _strip_send_template_ids(entry.graph_preview)
        # Drop goal_node_id from graph_dict before re-validation — the
        # workflow service's WorkflowCreate carries it separately.
        goal_node_id = entry.graph_preview.get("goal_node_id")

    payload = WorkflowCreate(
        name=base_name,
        description=entry.description,
        category=entry.category,
        folder_id=folder_id,
        is_marketing=entry.is_marketing,
        re_enrollment_rule=entry.re_enrollment_rule,
        graph=WorkflowGraph.model_validate(graph_dict),
        goal_node_id=goal_node_id,
        stop_rules=list(entry.stop_rules),
    )

    try:
        return await workflows_service.create_workflow(
            session, org_id=org_id, user_id=user_id, payload=payload
        )
    except DuplicateWorkflowName:
        # Auto-suffix on collision — even when an operator-supplied
        # name happens to clash, the gallery clone path is forgiving
        # (matches the spec's "idempotent on duplicate name → appends
        # `(2)` suffix" requirement).
        existing = await _existing_names_in_org(session, org_id=org_id)
        bumped = _next_unique_name(base_name, existing)
        payload = WorkflowCreate(
            name=bumped,
            description=entry.description,
            category=entry.category,
            folder_id=folder_id,
            is_marketing=entry.is_marketing,
            re_enrollment_rule=entry.re_enrollment_rule,
            graph=WorkflowGraph.model_validate(graph_dict),
            goal_node_id=goal_node_id,
        )
        return await workflows_service.create_workflow(
            session, org_id=org_id, user_id=user_id, payload=payload
        )


async def _existing_names_in_org(session: AsyncSession, *, org_id: uuid.UUID) -> set[str]:
    """Cached single-shot lookup of every workflow name in the org —
    avoids N+1 retries when auto-uniqifying."""
    from src.app.core.workflows import data_access as _da

    rows = await _da.list_workflow_names(session, org_id=org_id)
    return set(rows)


__all__ = [
    "CATALOG",
    "GalleryTemplate",
    "clone_from_gallery",
    "get_template",
    "list_gallery",
]
