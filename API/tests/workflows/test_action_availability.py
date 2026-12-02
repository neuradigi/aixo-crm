"""Which steps exist and which can go live (`tasks/workflow-builder-contract`
step 2): never-built placeholders are gone; steps that can't work yet are
registered unavailable with a reason (saved ones keep running); every
gallery / preset graph passes the draft tier; and (step 16, D1) every step
that can go live has a settings model."""

from __future__ import annotations

import pytest

from src.app.core.workflows import seeds, templates_gallery
from src.app.core.workflows.actions import (
    _clear_registry_for_tests,
    _register_builtins,
    flow_control,
    get_spec,
    lifecycle,
    list_specs,
    records,
    routing,
    send,
    tagging,
)
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.schemas import WorkflowGraph

_UNAVAILABLE = {
    "send.slack",
    "send.facebook",
    "send.instagram",
    "send.push",
    "tagging.set_lead_score",
    "routing.territory",
    "routing.skill",
    "lifecycle.enroll_in_sequence",
    "lifecycle.remove_from_sequence",
    "flow_control.log_internal_note",
}


@pytest.fixture(autouse=True)
def _all_actions():
    _clear_registry_for_tests()
    _register_builtins()
    for module in (flow_control, lifecycle, records, routing, send, tagging):
        module.register()
    yield


@pytest.mark.parametrize(
    "action_type",
    [
        "record.create_quote",
        "record.create_order",
        "lifecycle.block_contact",
        "lifecycle.archive_contact",
    ],
)
def test_never_built_placeholders_are_gone(action_type):
    assert get_spec(action_type) is None


@pytest.mark.parametrize("action_type", sorted(_UNAVAILABLE))
def test_steps_that_cannot_work_yet_are_unavailable_with_a_reason(action_type):
    spec = get_spec(action_type)
    assert spec is not None, "still registered, so saved steps keep running"
    assert spec.available is False
    assert spec.unavailable_reason


@pytest.mark.parametrize(
    "action_type",
    [
        "send.email",
        "send.whatsapp",
        "send.sms",
        "routing.round_robin",
        "branch.switch",
        "tagging.add_to_list",
        "tagging.remove_from_list",
    ],
)
def test_working_steps_stay_available(action_type):
    spec = get_spec(action_type)
    assert spec is not None and spec.available is True


def test_every_step_that_can_go_live_has_a_settings_model():
    # Trigger nodes are checked by the graph itself (event type + conditions).
    missing = sorted(
        action_type
        for action_type, spec in list_specs().items()
        if spec.available and spec.config_model is None and action_type != "trigger"
    )
    assert missing == []


@pytest.mark.parametrize("entry", templates_gallery.CATALOG, ids=lambda e: e.id)
def test_every_gallery_graph_passes_the_draft_tier(entry):
    # The installer reads goal_node_id off the preview, then stores the
    # graph without it (``seeds._build_seed_workflow``).
    graph = {k: v for k, v in entry.graph_preview.items() if k != "goal_node_id"}
    validate_graph(WorkflowGraph.model_validate(graph))


@pytest.mark.parametrize("spec", seeds._PRESET_SPECS, ids=lambda s: s.name)
def test_every_preset_graph_passes_the_draft_tier(spec):
    graph = seeds._build_preset_graph(spec, template_id="00000000-0000-0000-0000-000000000001")
    validate_graph(WorkflowGraph.model_validate(graph))
