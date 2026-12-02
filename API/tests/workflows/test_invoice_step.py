"""Create invoice (`tasks/workflow-builder-contract` step 13): the step saves
its lines in a bounded shape the engine reads; running it is covered in
`test_record_actions.py`."""

from __future__ import annotations

import pytest

from src.app.core.workflows.actions import records as records_module
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph


@pytest.fixture(autouse=True)
def _record_actions():
    records_module.register()


def _graph(config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "lead.created"}),
            GraphNode(id="n1", type="record.create_invoice", config=config),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="n1")],
    )


_LINE = {"description": "Consultation for {{contact.full_name}}", "qty": 2, "unit_price": 499.5}


def test_an_invoice_with_lines_goes_live():
    validate_graph(
        _graph({"notes": "Thanks!", "lines": [_LINE, {**_LINE, "tax_pct": 18}]}), live=True
    )


def test_an_invoice_without_lines_saves_as_a_draft_only():
    validate_graph(_graph({"notes": "Thanks!"}))
    with pytest.raises(InvalidGraph):
        validate_graph(_graph({"notes": "Thanks!"}), live=True)


@pytest.mark.parametrize(
    "config",
    [
        {"lines": []},
        {"lines": [_LINE] * (records_module.MAX_INVOICE_LINES + 1)},
        {"lines": [{**_LINE, "qty": 0}]},
        {"lines": [{**_LINE, "qty": records_module.MAX_LINE_QTY + 1}]},
        {"lines": [{**_LINE, "unit_price": -1}]},
        {"lines": [{**_LINE, "unit_price": 10_000_000.01}]},
        {"lines": [{**_LINE, "unit_price": 1.005}]},
        {"lines": [{**_LINE, "tax_pct": 101}]},
        {"lines": [{**_LINE, "description": ""}]},
        {"items": [{"description": "Fee", "quantity": 1, "unit_price": 5, "tax_rate": 18}]},
        {"template_id": "a3f7c9e2-0000-4000-8000-000000000000", "amount": "100"},
    ],
)
def test_bad_or_old_invoice_settings_are_refused(config):
    with pytest.raises(InvalidGraph):
        validate_graph(_graph(config), live=True)
