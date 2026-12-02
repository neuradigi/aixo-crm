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


# --- Deal Won alert graph --------------------------------------------------


def _deal_won_graph() -> dict[str, Any]:
    """``lead.converted`` (a lead moved to Won) → notify its owner → goal.
    In-app, so it works without any outside connection (D17: the Slack
    version needed an org-level Slack connection that doesn't exist)."""
    trigger_id = "deal-won-trigger"
    notify_id = "deal-won-notify"
    goal_id = "deal-won-goal"
    nodes: list[dict[str, Any]] = [
        {
            "id": trigger_id,
            "type": "trigger",
            "position": {"x": 240, "y": 80},
            "config": {"event_type": "lead.converted", "conditions": None},
            "label": "Lead won",
        },
        {
            "id": notify_id,
            "type": "flow_control.notify_user",
            "position": {"x": 240, "y": 220},
            "config": {
                "recipient": {"kind": "lead_owner"},
                "title": "Deal won 🎉",
                "body": "{{lead.full_name}} just moved to Won.",
            },
            "label": "Tell the lead owner",
        },
        {
            "id": goal_id,
            "type": "flow_control.goal",
            "position": {"x": 240, "y": 360},
            "config": {"name": "Alert sent"},
            "label": "Alert sent",
        },
    ]
    edges: list[dict[str, Any]] = [
        {"id": "e-1", "source": trigger_id, "target": notify_id, "label": None},
        {"id": "e-2", "source": notify_id, "target": goal_id, "label": None},
    ]
    return {"nodes": nodes, "edges": edges, "goal_node_id": goal_id}


# --- Step 21: Lead Auto-Triage graph (the system-default day-one
# safety net). Matches the Salesforce / HubSpot / Zoho default-
# assignment pattern: every new lead gets a route + tag + notify +
# follow-up task; paid-ad leads are tagged on the way. Internal-only —
# no contact-facing sends. -------------------------------------------


def _lead_auto_triage_graph() -> dict[str, Any]:
    """Build the 8-node Lead Auto-Triage graph (D17: every step in the
    engine's own settings).

        trigger(lead.created)
          → branch.switch by source     # Google / Meta ads → tag "paid-ad"
          → routing.round_robin         # pick the role / people before going live
          → tagging.add_tag "auto-triaged"
          → flow_control.notify_user    # the lead owner — whoever routing picked
          → record.create_task          # follow-up for the lead owner, due tomorrow
          → flow_control.goal "Lead triaged"
    """
    trigger_id = "lead-triage-trigger"
    source_branch_id = "lead-triage-source-branch"
    paid_tag_id = "lead-triage-paid-tag"
    route_id = "lead-triage-route"
    tag_id = "lead-triage-tag"
    notify_id = "lead-triage-notify"
    task_id = "lead-triage-task"
    goal_id = "lead-triage-goal"

    nodes: list[dict[str, Any]] = [
        {
            "id": trigger_id,
            "type": "trigger",
            "position": {"x": 360, "y": 40},
            "config": {"event_type": "lead.created", "conditions": None},
            "label": "New lead created",
        },
        {
            "id": source_branch_id,
            "type": "branch.switch",
            "position": {"x": 360, "y": 180},
            "config": {
                "path": "source",
                "branches": [
                    {"label": "google_ads", "value": "google_ads"},
                    {"label": "meta_ads", "value": "meta_ads"},
                ],
            },
            "label": "By source",
        },
        {
            "id": paid_tag_id,
            "type": "tagging.add_tag",
            "position": {"x": 640, "y": 320},
            "config": {"tag": "paid-ad"},
            "label": "Tag paid ad",
        },
        {
            "id": route_id,
            "type": "routing.round_robin",
            "position": {"x": 360, "y": 460},
            # Pick the role / people before going live (an org's roles
            # aren't known to the gallery).
            "config": {},
            "label": "Round-robin assign",
        },
        {
            "id": tag_id,
            "type": "tagging.add_tag",
            "position": {"x": 360, "y": 600},
            "config": {"tag": "auto-triaged"},
            "label": "Tag auto-triaged",
        },
        {
            "id": notify_id,
            "type": "flow_control.notify_user",
            "position": {"x": 360, "y": 740},
            # The lead owner is read live, so it's whoever the round robin
            # just assigned.
            "config": {
                "recipient": {"kind": "lead_owner"},
                "title": "New lead assigned to you",
                "body": "{{lead.full_name}} from {{lead.source}}",
            },
            "label": "Notify assignee",
        },
        {
            "id": task_id,
            "type": "record.create_task",
            "position": {"x": 360, "y": 880},
            "config": {
                "title": "Follow up with {{lead.full_name}}",
                "description": (
                    "Lead from {{lead.source}}. Contact: {{contact.email}} / {{contact.phone}}"
                ),
                "assignee": {"kind": "lead_owner"},
                "related_to": "lead",
                "due_in_days": 1,
                "priority": "med",
            },
            "label": "Follow-up task",
        },
        {
            "id": goal_id,
            "type": "flow_control.goal",
            "position": {"x": 360, "y": 1020},
            "config": {"name": "Lead triaged + assigned"},
            "label": "Lead triaged",
        },
    ]

    edges: list[dict[str, Any]] = [
        {"id": "e-1", "source": trigger_id, "target": source_branch_id, "label": None},
        # Paid-ad sources get tagged, then join the main path.
        {"id": "e-2a", "source": source_branch_id, "target": paid_tag_id, "label": "google_ads"},
        {"id": "e-2b", "source": source_branch_id, "target": paid_tag_id, "label": "meta_ads"},
        {"id": "e-2c", "source": source_branch_id, "target": route_id, "label": "default"},
        {"id": "e-3", "source": paid_tag_id, "target": route_id, "label": None},
        # Main flow
        {"id": "e-4", "source": route_id, "target": tag_id, "label": None},
        {"id": "e-5", "source": tag_id, "target": notify_id, "label": None},
        {"id": "e-6", "source": notify_id, "target": task_id, "label": None},
        {"id": "e-7", "source": task_id, "target": goal_id, "label": None},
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
        # rebuilt as the intake graph. Internal-only (round-robin
        # assign + tag + notify + follow-up task) — no contact-facing
        # email send.
        id="lead.auto_triage",
        name="New Lead Auto-Triage",
        description=(
            "Round-robin assign every new lead to a sales rep, tag it "
            "(paid-ad leads too), notify the assignee and create a "
            "follow-up task."
        ),
        category=CATEGORY_SALES,
        channels=["internal"],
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
        # only (an in-app notification — no contact-facing message).
        id="internal.deal_won_alert",
        name="Deal Won Alert",
        description="Notifies the lead owner in the CRM when their lead moves to Won.",
        category=CATEGORY_INTERNAL,
        channels=["internal"],
        goal_node_label="Alert sent",
        est_setup_time_minutes=0,
        est_completion_rate_pct=100,
        screenshot_url=None,
        graph_preview=_deal_won_graph(),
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
    ``template_id`` removed — the clone can't go live until the
    operator picks a real template per step."""
    nodes = list(graph.get("nodes") or [])
    new_nodes: list[dict[str, Any]] = []
    for node in nodes:
        node_type = str(node.get("type") or "")
        if node_type.startswith("send.") or node_type.startswith("record.create_"):
            new_config = dict(node.get("config") or {})
            new_config.pop("template_id", None)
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
        graph_dict, _ = _sequences.build_graph(seq, template_ids)
    else:
        graph_dict = _strip_send_template_ids(entry.graph_preview)

    # The server derives the goal from the graph (``graph.goal_node_id``).
    payload = WorkflowCreate(
        name=base_name,
        description=entry.description,
        category=entry.category,
        folder_id=folder_id,
        is_marketing=entry.is_marketing,
        re_enrollment_rule=entry.re_enrollment_rule,
        graph=WorkflowGraph.model_validate(graph_dict),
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
        return await workflows_service.create_workflow(
            session,
            org_id=org_id,
            user_id=user_id,
            payload=payload.model_copy(update={"name": bumped}),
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
