"""workflow_goal_from_graph — every workflow's goal is its Goal step.

workflow-builder-contract Step 6b (D10). The server now derives
``tbl_workflows.goal_node_id`` from the graph on every save: the id of the
one ``flow_control.goal`` step, or NULL without one. The canvas never sent
it, so Goal steps people added by hand were never counted. This sets the
same value on existing rows. A row with more than one Goal step keeps its
value; its next save asks to remove the extra Goal step.

Downgrade is a no-op: the values are what each graph says.

Revision ID: 0258_workflow_goal_from_graph
Revises: 0257_upgrade_sequence_seeds
Create Date: 2026-12-02 10:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0258_workflow_goal_from_graph"
down_revision: str | None = "0257_upgrade_sequence_seeds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        WITH goals AS (
            SELECT w.id,
                   count(n.node) AS goal_count,
                   min(n.node ->> 'id') AS goal_id
            FROM tbl_workflows w
            LEFT JOIN LATERAL jsonb_array_elements(
                CASE WHEN jsonb_typeof(w.graph -> 'nodes') = 'array'
                     THEN w.graph -> 'nodes' ELSE '[]'::jsonb END
            ) AS n(node) ON n.node ->> 'type' = 'flow_control.goal'
            GROUP BY w.id
        )
        UPDATE tbl_workflows w
        SET goal_node_id = goals.goal_id
        FROM goals
        WHERE goals.id = w.id
          AND goals.goal_count <= 1
          AND w.goal_node_id IS DISTINCT FROM goals.goal_id
        """
    )


def downgrade() -> None:
    """No-op — see the module docstring."""
