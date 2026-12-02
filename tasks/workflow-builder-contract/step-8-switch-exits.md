# Step 8 — Switch with one exit per case

## Goal

A Switch step picks a field of the trigger event, has one exit per case on the canvas plus
`default`, and saves what the engine runs. Before: the editor saved `cases` (never read by the
engine) and the node had only a `default` exit, so every run went `default`.

## Scope

1. Engine contract: `BranchSwitchConfig` — `path` + `branches` (`label` = exit, `value` = what
   picks it; 1-50). Exit names must be distinct and can't be `default`. Draft may wait for its
   cases; live needs them.
2. The switch reads its value like If/else: trigger field paths against the run's current lead /
   contact (`flow_control._condition_root`).
3. Save check (both tiers): every exit leaving an If/else or Switch must belong to one of its
   arms / cases or the fallback (`else` / `default`) — an edge no case can take is refused.
4. Display keys written into `config` before step 3b (`label`, `__valid`) are skipped by the
   config check instead of refused, so built-ins installed earlier (Lead Auto-Triage's switches)
   still save and validate.
5. Canvas: a node's exits come from `outputsOf(node)` — the registry's `outputsFor(config)` for
   Switch (one per case, then `default`), the fixed list otherwise; used by the node card, edges,
   drag-to-connect and tap-to-add. `updateNodeConfig(…, exitRenames)` moves or drops a node's
   edges with a renamed / removed case in the same undo step. Loading a graph turns a legacy
   `cases` list into cases.
6. Switch editor: field picker over the trigger event's fields (same loader as If/else), cases
   from the field's value list (lead sources, stages, …) or typed text / numbers; changing the
   field clears the cases and their edges (undo brings them back); the problem is named in place.

Lead Auto-Triage's switch content (`lead.source` values that don't exist, a `lead.score_band`
field nothing provides) is the gallery rewrite in step 16.

## Tests

`test_switch.py` (editor shape goes live; legacy `config.label` tolerated; draft without cases
saves, live doesn't; duplicate / `default` exits refused; an exit no case uses refused; current
lead and trigger paths pick the case, numbers match numbers; no match → `default`) ·
`test_if_else.py` (old shape still refused) · `test_branch_handler.py`, `test_graph_validator.py`,
`test_action_availability.py` (every gallery graph incl. Auto-Triage passes the draft tier) ·
`ng build`, eslint, prettier · manual: Switch after "Lead status changed" → field Status → add
cases Won, Lost → the node shows exits won / lost / default → connect them → rename a case → its
edge follows; remove a case → its edge goes; turning the workflow on works.
