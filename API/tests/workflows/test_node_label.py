"""A step's display name lives on the node (`tasks/workflow-builder-contract`
step 3b); graphs saved earlier keep it in ``config``. Readers prefer the
node-level label and fall back to the old spot."""

from __future__ import annotations

import pytest

from src.app.core.workflows.analytics import _node_label


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        ({"id": "n1", "label": "Welcome email", "config": {"label": "Send"}}, "Welcome email"),
        ({"id": "n1", "label": None, "config": {"label": "Send"}}, "Send"),
        ({"id": "n1", "label": "  ", "config": {"name": "Won"}}, "Won"),
        ({"id": "n1", "config": {}}, "n1"),
    ],
)
def test_node_level_label_wins_then_old_config_spot_then_id(node, expected):
    assert _node_label(node, node["id"]) == expected
