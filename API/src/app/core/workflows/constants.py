"""Workflow constants shared by the engine and the graph validator.

Wait steps exist under two spellings: ``flow_control.*`` (what the canvas
writes) and the older ``flow.*`` (saved graphs, seeds). Both name sets live
here so the engine and the validator can't drift apart again
(``tasks/workflow-sequences`` Step 4).
"""

from __future__ import annotations

#: "Wait (delay)" — pause for ``config.delay_seconds``.
DELAY_WAIT_TYPES = frozenset({"flow.wait", "flow_control.wait"})

#: "Wait for event" — pause until a matching event or
#: ``config.max_wait_seconds``.
EVENT_WAIT_TYPES = frozenset({"flow.wait_for_event", "flow_control.wait_for_event"})

#: Bounds on any wait (``tasks/workflow-builder-contract`` D16).
MIN_WAIT_SECONDS = 60
MAX_WAIT_SECONDS = 30 * 24 * 60 * 60

#: Category of the single-step preset workflows every org is seeded with
#: (``core.workflows.seeds.install_preset_workflows``) — the sentinel the
#: workflows page, migrations and the approval auto-on use to find them
#: without a schema change.
PRESET_CATEGORY = "Preset Workflow"
