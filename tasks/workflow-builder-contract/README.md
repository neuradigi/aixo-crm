# Workflow builder ↔ engine contract

**Goal:** every step a user can add on the workflow canvas saves in exactly the shape the
engine runs, asks for people / templates / workflows / tags with dropdowns (never typed IDs),
and steps that cannot work are not offered.

**Why:** the canvas and the engine drifted apart. Only `send.email`, `send.whatsapp` and the
plain flow steps work end to end. Most other steps either use a type name the engine doesn't
register (the run errors), save settings under keys the engine never reads (the step is
skipped), or can't even be saved. Users find out only when a run fails — or never, when a
step is silently skipped.

Audit sources (2026-12-01, verified in code): three read-only audits of
`APP/.../workflows/canvas/` vs `API/src/app/core/workflows/`, plus direct checks of
`engine.py:415-431` (dispatch on the literal type), `graph.py:210-225` (registry check only
for `action.*` / `send.*`), `events/conditions.py:60-77` (supported ops).

---

## Current state

### Step types the engine doesn't register → every run errors (`ActionNotRegistered`)

| Canvas type | Engine type |
|---|---|
| `tag.add` / `tag.remove` | `tagging.add_tag` / `tagging.remove_tag` |
| `lifecycle.set_score` | `tagging.set_lead_score` |
| `lifecycle.enroll_workflow` / `remove_workflow` | `lifecycle.enroll_in_workflow` / `remove_from_workflow` |
| `lifecycle.enroll_sequence` / `remove_sequence` | `lifecycle.enroll_in_sequence` / `remove_from_sequence` |
| `record.update_contact` / `update_lead` | `record.update_contact_field` / `update_lead_field` |
| `lifecycle.block` / `lifecycle.archive` | `lifecycle.block_contact` / `archive_contact` (both raise `ActionNotImplemented`) |
| `list.add` / `list.remove` | `tagging.add_to_list` / `remove_from_list` (both raise `ActionNotImplemented`) |
| `record.update_appointment` | none |

Save doesn't catch it: `graph.py:215` checks the registry only for `action.*` / `send.*`.

### Saved settings the engine never reads → step skipped or wrong

| Step | Canvas writes | Engine reads |
|---|---|---|
| Trigger | conditions as `{kind:'leaf'\|'and'\|'or'\|'not'}`; ops incl. `is_empty`, `is_not_empty`, `changed_to` | `{op,path,value}` / `{all}` / `{any}` / `{not}`; ops `eq neq gt gte lt lte in not_in contains starts_with ends_with matches exists is_null` — any canvas condition → **422 on save** |
| Trigger | `re_enrollment_rule` in node config | workflow-level `re_enrollment_rule` |
| If/else (`branch.if`) | `conditions`; edges `yes` / `no` | `branches:[{label,conditions}]`; **requires an `else` edge** → 422 on save |
| Switch (`branch.switch`) | `cases: string[]`; outputs fixed to `default` | `branches:[{label,value}]` — always takes `default` |
| Wait | `delay_seconds` only after the user edits it | `delay_seconds`; absent → **60 s** although the UI shows "1 hour" |
| Goal | `name`, `outcome_label` | workflow-level `goal_node_id` (never sent by the canvas) |
| Call webhook | `body`, headers as `"Key: Value"` text, status codes as CSV, GET/PUT/PATCH | `body_template`; `headers` dict (`dict(text)` raises → run errors); `expected_status_codes` int list; POST only |
| Notify user | `workflow.owner` / `lead.owner` / `contact.assigned_to` | `workflow_owner` / `lead_owner` / `specific_user` + `user_id` |
| Update field | `field_key`, `value_source` | `field_path`; `value` always template-rendered |
| Create task | `assignee` (kind); due default not saved | `assignee_user_id`; `due_in_days` |
| Create note | `entity` | always the contact |
| Create appointment | `assignee`, `schedule_in_hours`, `duration_minutes` | `assigned_to_id` (**required** → always skipped), `delay_days`, `duration_min` |
| Create invoice | `template_id`, `amount`, `due_in_days` | `items[{description,quantity,unit_price,tax_rate}]`, `notes` |
| Round robin / least loaded | `pool_type`, `pool_value` | `pool` = `role:<name>` \| `users:<csv>` |
| Specific user | `specific_user_id` | `user_id` |
| Lead score | `mode` = set/add/subtract | `operation` = set/increment/decrement, `threshold` |
| Enroll / remove workflow | `target_id` | `workflow_id` |
| Slack | `slack_channel` | `webhook_url` (https) → always skipped |
| SMS / FB / IG / Push | typed "template UUID" | `template_id` — but the engine never checks the template's channel, status or active flag (`send.py:523-587`) |
| FB / IG / Push recipient | `contact.fb_psid`, `contact.ig_id`, `contact.assigned_to`, `workflow.owner` | resolvers exist only for `contact.email`, `contact.phone`, `user.email`, `lead.owner`, `custom` (`recipients.py:416-420`) |

### Engine bugs

- `routing.py:132` filters `Role.organization_id` (no such attribute) → every `role:` pool crashes.
- `records.py:508-519` builds `InvoiceLineCreate(quantity, tax_rate)` and calls `add_line(user_id=…)`; the schema wants `qty` / `tax_pct` and `add_line` has no `user_id` → every line silently dropped. `currency` is ignored by `InvoiceCreate`.
- `lifecycle.py:384` reads `EnrollmentResultRow.status` (no such field) → `enroll_in_sequence` errors after enrolling.
- `enroll_in_workflow` has no self-enrollment guard (a `never` re-enrollment rule could loop).
- Seeded "New Lead Auto-Triage" (`templates_gallery.py:211-357`, `auto_activate=True` → **active in every org**) uses keys its handlers don't read: `routing.round_robin {"role","fallback_role"}`, `tagging.add_tag {"tags":[…]}`, `record.update_*_field {"fields"}`, `create_task {"assigned_to_id","due_in_hours"}`, `send.slack {"channel","message"}`, `{{routing.assignee_id}}`.

Local dev DB: only seeded workflows use the affected step types (3 active auto-triage, 3 draft `send.sms`).

---

## Decisions

**D1. The engine is the contract.** Type names and config keys follow the registered handlers
and their tests; the canvas changes to match. Backend changes only where the engine itself is
wrong (bugs above) or needs a small addition named below.

**D2. One contract file, read by both sides.** New
`APP/src/app/features/user/core/workflows/canvas/node-contract.json`: for every canvas step
`{type, hidden, defaultConfig, requiredPicks}`. `node-type-registry.ts` imports it (labels,
icons and colours stay in TS). A backend test reads the JSON (path pattern from
`tests/shared/test_validators.py`, but with the real `APP` casing) and asserts:
- every visible type is registered and is not a placeholder that raises `ActionNotImplemented`;
- running each visible handler with its `defaultConfig` + test values for its
  `requiredPicks` never ends in a "missing / unknown key" skip.
So a future mismatch fails CI instead of failing a customer's run.

**D3. Save rejects unknown steps.** `graph.py` check #9 covers every non-trigger,
non-condition node (all flow types are already registered). New / edited workflows can no
longer carry an unregistered type.

**D4. Saved workflows with old steps are flagged, not converted** (user decision 2026-12-01).
The canvas keeps the old type names as "legacy" entries: not in the palette, rendered with an
"Outdated step — remove it and add it again" editor. Active workflows keep running exactly as
today until someone edits them; D3 then requires the outdated step to be replaced before
saving. Nothing starts behaving differently on its own.

**D5. Steps that can't work are hidden from the palette** (`hidden: true` in the contract),
with the reason recorded:
- Create quote, Add/Remove contact group, Block contact, Archive contact, Update appointment — not built in the engine.
- Enroll in / remove from sequence — sequences are absorbed into workflows; use the workflow steps.
- Territory / skill assignment — need a per-user map editor (follow-up).
- Switch — needs per-case exits, which the canvas can't render (exits are fixed per type); If/else covers the common case (follow-up).
- Send Facebook / Instagram / Push — no way to address a contact on those channels (no resolver for the contact's page-scoped / IG / device id). Follow-up with a resolver.
An existing workflow that already uses one shows it as "Not available yet".

**D6. Conditions.** One frontend converter between the builder's tree and the engine format
(`{kind:'and'}` ↔ `{all}`, `or` ↔ `any`, `not` ↔ `not`, leaf ↔ `{op,path,value}`), applied
by the trigger and If/else editors on load and save. The operator list becomes the engine's
list with friendly labels ("has no value" = `is_null`, "has a value" = `exists`,
"matches pattern" = `matches`); `is_empty`, `is_not_empty`, `changed_to` are removed.
If/else saves `branches:[{label:'yes', conditions}]`; its second exit is labelled `else`
(shown as "No").

**D7. Workflow-level fields come from nodes on save.** The canvas sends `re_enrollment_rule`
from the trigger node and `goal_node_id` from the goal node (at most one goal node; a second
is a save error).

**D8. Pickers** — the newest shared controls only (`crm-mobile-select`, `searchable` where
lists are long; `crm-tag-input`), per the design-refresh rule:
- Templates: the existing `buildTemplateOptions` (`send-editor-shared.ts`), filtered by channel, published, active.
- Staff: `UsersDirectoryService` (active only) — ids are the legacy UUIDs every handler expects.
- Roles: the `/roles` list.
- Workflows: `WorkflowsApiService.list({status:'active'})`, excluding the workflow being edited.
- Tags: `crm-tag-input` (single tag) with `injectContactTagSuggestions()`.
- Fields (update field): the entity's custom + standard fields; saved as `field_path`.
A stored value no longer in its list shows "(unavailable)" so the user can see and re-pick it.

**D9. Backend changes (small, each with a test):**
- Routing: fix `Role.org_id`; add pool kind `role_id:<uuid>` (roles can be renamed; `role:<name>` stays for old configs). The canvas saves `role_id:` or `users:`.
- Invoice: build lines with `qty` / `tax_pct`; call `add_line` with its real signature; drop the ignored `currency`.
- `enroll_in_workflow`: refuse enrolling into the workflow that is running.
- `create_task`: accept `assignee: "lead_owner" | "contact_owner"` besides `assignee_user_id`, and link the task to the run's lead / contact.
- Adapter sends (SMS): skip when the template's channel ≠ the step's channel, or it isn't published / active (same rule `send.whatsapp` already has).
- Call webhook: parse `headers` inside the existing `try` so bad headers skip instead of erroring the run.

**D10. Auto-Triage.** The gallery template is rewritten with real keys. Existing installed
copies are **not** rewritten automatically — that would make an active workflow start assigning
and tagging in every org without anyone choosing it. The report gives SQL to list them; fixing
existing copies is the user's call.

### Benchmark (unsourced — no `PRODUCT_BRIEF.md`)
HubSpot workflows, ActiveCampaign automations and Zapier validate each action when the
automation is saved / turned on and flag incomplete actions on the canvas; every action asks
for owners, templates, lists and tags by picker, never by ID; actions a plan doesn't support
are shown as locked, not offered and then failing. Our deliberate differences: unbuilt steps
are hidden rather than shown locked (fewer dead ends while the builder is fixed); old saved
steps are flagged for manual replacement instead of auto-migrated (D4).

---

## Cases

- **A edits a workflow while B edits the same one** → unchanged (existing `If-Match` version check).
- **Active workflow containing an old `tag.add` step** → keeps running as today; when opened, the step reads "Outdated"; saving requires replacing it.
- **Picked template later archived / unpublished** → picker shows "(unavailable)"; the SMS/email step skips at run time (D9) instead of sending a draft.
- **Picked staff member deactivated** → shown "(unavailable)"; routing / task / notify skip or fall back per handler.
- **Role renamed after a round-robin step was saved** → `role_id:` keeps working; an old `role:<name>` config stops matching (unchanged).
- **Workflow enrolls contacts into itself** → refused (D9).
- **Workflow enrolls into a draft workflow** → picker lists active workflows only; the engine already refuses non-active targets.
- **Two goal nodes** → save error naming the second one.
- **Condition on a field that is absent** → engine semantics (`exists` / `is_null`) as labelled.
- **Webhook headers typed with a bad line** → the editor rejects the line; the engine skips rather than errors.
- **Invoice with zero lines** → editor requires at least one line.
- **What is asserted by the caller?** Graph content is user input: D3 + the existing validators check it; ids picked in dropdowns are still validated by each handler (membership / org) at run time.

---

## Tests (named before the code)

- Contract test (D2): every visible contract type is registered and not a placeholder; each handler run with `defaultConfig` + picks never skips for a missing / unknown key.
- `validate_graph` rejects a node with an unregistered type (`tag.add`) with a 422 naming it.
- Condition converter round-trip: builder tree → engine format → builder tree is identity for and/or/not/leaf; every builder operator is in `SUPPORTED_OPS`.
- A trigger with a condition and an If/else saved from canvas JSON passes `validate_graph` and routes `yes` / `else` correctly at run time.
- Saving with two goal nodes fails; one goal node sets `goal_node_id`.
- Wait added with defaults waits 3600 s.
- `role_id:` pool assigns a member of that role; `role:<name>` no longer crashes.
- Invoice step creates a draft with its lines (count, qty, tax).
- `enroll_in_workflow` into itself → skipped, run not started.
- `create_task` with `assignee: lead_owner` assigns the lead's owner and links the task to the lead.
- SMS step with an email template / draft template → skipped with a reason.
- Webhook with malformed headers → skipped, not errored.
- Notify `specific_user` + `user_id` delivers to that user.
- Frontend: `ng build`, eslint, prettier per step; manual checklist per step file.

---

## Steps

| # | Step | Main files |
|---|---|---|
| 1 | Contract file + parity test + save rejects unknown types (backend) | `node-contract.json` (new), `graph.py`, 1 test file |
| 2 | Canvas uses canonical type names; legacy entries ("Outdated step"); hidden steps out of the palette | `node-type-registry.ts`, `node-palette.component.ts`, `node-editor.component.(ts\|html)`, legacy editor (new) |
| 3 | Conditions: converter, operators, trigger + If/else | `conditions-builder.component.ts`, `editor-contract.ts`, converter (new), `branch-editor`, `trigger-editor` |
| 4 | Workflow-level fields + Wait default + Goal | `workflow-canvas.page.ts`, `canvas-state.service.ts`, `wait-editor`, `goal-editor` |
| 5 | Assignment: role / people / specific-user pickers; `role_id:` pool; crash fix | `routing-editor`, `routing.py`, tests |
| 6 | Tags, lead score, enroll/remove workflow pickers; self-enroll guard | `tagging-editor`, `enroll-editor`, `lifecycle.py`, tests |
| 7 | Update field (field picker), create note, create task (assignee + link) | `update-field-editor`, `create-note-editor`, `create-task-editor`, `records.py`, tests |
| 8 | Create appointment + create invoice (line items) + invoice bug | `create-appointment-editor`, `create-invoice-editor`, `records.py`, tests |
| 9 | Sends: SMS template picker; Slack webhook; channel/status check | `send-sms-editor`, `send-slack-editor`, `send.py`, tests |
| 10 | Call webhook + notify user | `webhook-editor`, `notify-user-editor`, `flow_control.py`, tests |
| 11 | Auto-Triage gallery template + SQL for existing copies | `templates_gallery.py`, tests |

Each step adds its nodes' entries to `node-contract.json` as it fixes them; step 1 starts the
file with every visible type the engine already runs correctly and marks the rest hidden or
pending, so the contract test passes at every step.

## Not in this track

- Switch with per-case exits; territory / skill map editors; FB / IG / Push contact resolvers.
- Typed dotted paths in Branch/trigger condition `path` (they get the existing datalist; a field picker is a follow-up).
- Merging the six routing mechanisms (see `tasks/whatsapp-assignment-scope/README.md`).
- Rewriting existing Auto-Triage copies (D10 — user's call with the SQL).
