# Step 16 — Gallery and presets in the engine's own settings; every step has a model

## Goal

Every ready-made workflow (gallery and presets) uses settings the engine reads, and every step
type that can go live has a settings model (D1, D17). The "no model" list is now empty.

## Scope

1. The last settings models:
   - `WaitConfig`, for `flow_control.wait` and the older `flow.wait`. It holds the duration
     / days-at-time / until keys; their limits stay with `wait_timing` (graph check 8).
   - `WaitForEventConfig`, for `flow_control.wait_for_event` and `flow.wait_for_event`.
   - `ABSplitConfig`: two shares adding up to 100.
   - `GoalConfig`: an optional `name`.
   - `CreateNoteConfig`: `body`.
   - `NoSettings`, for `flow.end` and the two lifecycle marks. Those now need `leads.write`
     / `contacts.write` to go live (D5).
   - `trigger` stays without a model: the graph checks its event type and conditions itself.
2. Bug fixed: **Mark converted did nothing.** It sent `LeadUpdate(status="won")`, and the lead
   update has no `status` field. It now moves the lead to the pipeline's Won stage through the
   pipeline engine (status, won time, `lead.converted`), and skips with `no_won_stage` when
   the pipeline has none.
3. Gallery (D17):
   - **New Lead Auto-Triage** (8 steps):
     - The source switch now uses the real `source` field and real values (Google Ads /
       Meta Ads → tag `paid-ad`).
     - The score switch is gone: `lead.created` carries no score.
     - The Slack step is gone: it can't run without an org Slack connection.
     - Routing → tag `auto-triaged` → notify the lead owner → follow-up task → goal.
   - **Deal Won Alert** (renamed from "Deal Won Alert (Slack)"): `lead.converted` → notify
     the lead owner in the CRM → goal. It can go live as installed.
   - The display names moved to the node `label`.
4. Presets:
   - The three task / follow-up presets (Task Assigned, Lead Follow-up Scheduled, Task
     Completed) still saved the old `{kind, path}` recipient, which the step-14 email model
     refused. They now save `custom` + `recipient_custom`, like User Welcome.
   - A delayed preset writes `flow_control.wait` with only `delay_seconds`.
   - Every gallery and preset graph passes the draft tier; the presets also pass the live
     tier.
5. Canvas:
   - The goal editor dropped "Outcome label" (nothing read it; runs record `goal_reached`).
   - The lifecycle editor dropped its reason fields (never read) and now says what the step
     does.
   - The note editor dropped "Attach to" (the note always goes on the contact).
   - Loading a graph drops those keys.

**Installed copies are not rewritten** (D17, the owner's call). This lists existing orgs' copies
of the old gallery graphs; they show "Needs attention" until edited or re-installed:

```sql
SELECT org_id, id, name, status
FROM tbl_workflows
WHERE name IN ('New Lead Auto-Triage', 'Deal Won Alert (Slack)')
  AND (graph::text LIKE '%"send.slack"%'
       OR graph::text LIKE '%lead.score_band%'
       OR graph::text LIKE '%"fields"%');
```

## Tests

Backend tests are written but **not run yet**. The user will run them in the later full
regression.

- `test_action_availability.py`: every step that can go live has a settings model (the list
  is empty); the gallery and preset draft-tier tests still cover every graph.
- `test_system_default.py`: Auto-Triage's 8-step shape (one switch, two tags, no Slack);
  "Deal Won Alert".
- `test_gallery_clone.py`: the template-stripping test uses the nurture sequence (Deal Won has
  no send step now).
- `test_preset_workflow_seeds.py`: a delayed preset uses `flow_control.wait` with only
  `delay_seconds`.
- `test_lifecycle_actions.py`: Mark converted moves the lead to Won. This was one of the
  already-failing tests, because of this bug.
- Frontend: `ng build`, eslint and prettier are clean.
- Manual:
  - Install New Lead Auto-Triage → pick the routing pool → turn on → a Meta Ads lead gets
    tagged `paid-ad` and `auto-triaged`.
  - Deal Won Alert turns on as installed, and the lead owner is notified when a lead moves
    to Won.
