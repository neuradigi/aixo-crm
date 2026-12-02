# Workflow builder ↔ engine contract (v3)

> Paused after step 6a (2026-12-01) to run `tasks/workflow-sequences`; **resumed 2026-12-02 at 6b**.
> Sequences delivered the Wait half of 6c and most of 16's gallery rewrite.

**Goal:** every step a user can add on the workflow canvas saves in exactly the shape the
engine runs, is checked when the workflow is saved (whatever the entry point), asks for people /
templates / workflows / tags / fields with pickers, and cannot reach across companies or loop.
Steps that can't work are not offered.

**v2 (2026-12-01)** replaces the first plan after three reviews (attacker, architect, absence)
found its contract mechanism couldn't catch the main bug class (keys the engine ignores), and
that making steps work switches on code whose safety checks never ran. Live safety problems
were fixed first in `tasks/workflow-safety/` (SSRF-safe webhooks, custom-field merge, built-ins
as drafts) and `tasks/whatsapp-assignment-scope/` (assignees only from the conversation's org;
`users.data_access.filter_active_member_uuids`).

---

## Current state (verified in code, 2026-12-01)

Only `send.email`, `send.whatsapp` and the plain flow steps work end to end.

**Canvas step types the engine doesn't register** (every run errors with `ActionNotRegistered`;
save doesn't catch it — `graph.py:215` checks the registry only for `action.*` / `send.*`):
`tag.add/remove` (engine `tagging.add_tag/remove_tag`), `lifecycle.set_score`
(`tagging.set_lead_score`), `lifecycle.enroll_workflow/remove_workflow`
(`lifecycle.enroll_in_workflow/remove_from_workflow`), `lifecycle.enroll_sequence/remove_sequence`,
`record.update_contact/update_lead` (`record.update_*_field`), `lifecycle.block/archive`,
`list.add/remove`, `record.update_appointment` (none).

**Settings the engine never reads:** trigger conditions in a different shape (save → 422);
If/else `yes`/`no` vs engine `branches` + required `else`; Switch `cases` vs `branches` (always
`default`); Wait without `delay_seconds` runs 60 s while the UI shows 1 hour; Goal needs a
workflow-level `goal_node_id` the canvas never sends; `re_enrollment_rule` saved in the trigger
node, read from the workflow row; webhook `body` / text headers / CSV statuses / GET-PUT-PATCH;
notify-user recipient names; update field `field_key`; create task `assignee` kind (engine
wants a UUID, task never linked); create appointment `assignee` / hours / minutes (required
`assigned_to_id` → always skipped); invoice `template_id` / `amount`; routing `pool_type` /
`pool_value` (engine `pool`), `specific_user_id` (engine `user_id`); lead score `mode`; enroll
`target_id` (engine `workflow_id`); Slack `slack_channel` (engine `webhook_url`); SMS/FB/IG/Push
typed "template UUID".

**Engine bugs:** `routing.py:132` `Role.organization_id` → every `role:` pool crashes;
invoice lines built with the wrong field names and an `add_line` signature that doesn't exist →
every line dropped; `lifecycle.py:384` reads a missing field → `enroll_in_sequence` errors after
enrolling; no self-/cycle-enrollment guard; `users:` pools, notify `specific_user` and picked
ids are never checked against the org; adapter sends and `send.email` accept a template of any
channel or status; `set_lead_score` is overwritten within the hour by rules-based scoring
(`leads/scoring.py`).

**Other gaps:** `PATCH /workflows/{id}` has no version check (last save wins); gallery seeds are
written straight to the DB, bypassing `validate_graph`; CI (`.github/workflows/quality.yml`)
runs ruff / bandit / pyright / prettier / eslint / tsc / jscpd but **not pytest**; the dev API
container mounts only `API/`, so backend tests can't read `APP/`.

Local dev DB: only seeded workflows use the affected types.

---

## Decisions (v3 — after the v2 reviews, 2026-12-01)

Sequencing: this track goes **before** `tasks/workflow-sequences` (on hold, owner decision
2026-12-01). Where both touch the same thing (Wait, seeds, step names, run subject, stop / goal),
this track decides now and sequences re-checks against it when it resumes.

**D1. The engine owns the contract — per action, in code.** `register_action(type, factory, *,
config_model=None, available=True, unavailable_reason=None, required_permission=None)` keeps an
`ActionSpec` per type. Config models use a shared base with `extra="forbid"` (nested rows too).
Handlers read config through the model **leniently at run time** (unknown keys ignored, so a
workflow that runs today keeps running) — strictness is a save-time property (D2). Models are
added per step as each step's editor is fixed; a test tracks the list of available actions
without a model and the last step empties it.

**D2. Two validation tiers, one path for every entry point** (create, update, activate, import,
rollback, clone, gallery install):
- **Draft tier** (saving a draft / paused workflow): structure as today; every *present* key of a
  modelled step is known and well-typed (missing required values are fine — autosave keeps
  working on half-built steps); unknown / legacy / unavailable step types are allowed but flagged.
- **Live tier** (activate, and any save of an active workflow): every step type registered and
  available, every modelled config complete, plus the org checks (D4) and permissions (D5).
- Trigger and flow nodes are validated too (no exemption); `condition.*` special cases are
  deleted (nothing produces them); Wait limits cover `flow_control.*` as well as `flow.*`.
- Every gallery / preset graph passes the draft tier; drafts installed from them need their
  pickers filled before they can go live.

**D3. The canvas is driven by the engine.** `GET /workflows/action-types` returns per type:
`available`, `unavailable_reason`, `permitted` (for the caller's role), `default_config`. The
palette offers available + permitted types; labels / icons stay in TS. Any saved node the
engine can't run renders in one shared "This step can't run — remove it" editor. `GraphNode`
gets a node-level `label` so display text and the client-side `__valid` flag leave `config`.

**D4. Every id a step holds is checked against the company.** Config-model fields that hold ids
are annotated with their kind (user, role, workflow, template, tag, stage, catalog item, contact
group, custom field); one org-scoped check in `workflows/graph_service.py` (service layer, reuses
`users.data_access.filter_active_member_uuids`, `conversations.template_send_service.
auto_send_blocker`, the custom-fields service, ...) reads each kind in one batch — no hand-kept
list. Id fields never accept variables. Unknown-or-foreign ids fail with one message
("not found in this organization"). Run time re-checks with `run.org_id` on every lookup.
Import clears ids not found in the org and lands the workflow as a draft with the cleared
fields listed.

**D5. Every step type can require a permission.** `required_permission` per action (webhook ->
`workflows.webhooks`; invoice -> the invoice-create key; update field / tag -> the entity's write
key; assignment -> the reassign key, ...), checked on every live-tier save and on activate:
the saver must hold the permission of **every** gated step in the graph (any edit to a graph
containing a webhook needs the webhook permission). Gallery install and seeding run as the
system.

**D6. Loops can't run away.** A run carries `chain_depth` (server-set, on the run row); events
published by a workflow action and `enroll_in_workflow` pass depth + 1; a run past depth 5 is
recorded as stopped (visible in run history). Enroll cycles among the org's active workflows are
refused at activation / live save, under a per-org lock; self-enroll is refused at run time.
Recorded limit: loops through outside systems (webhook -> external -> CRM API) restart at 0.

**D7. Placeholders are deleted; working duplicates are retired, not deleted** (as built, step 2).
Create quote, create order, block / archive contact only ever raised `ActionNotImplemented` —
deleted. The sequence steps (sequences are workflows; `enroll_in_workflow` replaces them) and Log
internal note (duplicate of Create note) still do something for workflows that already use them,
so they stay registered with `available=False`: saved ones keep running, new live workflows can't
add them. **Add / remove contact group is implemented** for static groups through the groups
service (`is_dynamic = False`) in step 10; until then it is unavailable.

**D8. Unavailable until they can work** (`available=False`, reason shown): Slack (needs an
org-level Slack connection), Send Facebook / Instagram / Push (no contact resolver), Change lead
score (rules-based scoring recomputes it hourly), Territory / skill routing (need map editors).
**Switch is in scope** (Auto-Triage depends on it): per-case exits rendered from its config.

**D9. Conditions.** The Automations builder moves to `features/user/core/shared/condition-builder/`
speaking only the engine AST (`{path, op, value}` / `all` / `any` / `not`, engine op names);
field specs and enum resolvers move from `core/automation/` to `core/events/` (which owns the
catalog + AST) behind a workflows endpoint. Trigger conditions, If/else and Switch use it; the
canvas's own builder is deleted. Branch nodes evaluate against the record's **current** lead /
contact (loaded before evaluation), not the trigger snapshot.

**D10. Workflow-level fields.** `re_enrollment_rule` lives on the workflow row only (trigger
editor edits it via canvas state, loaded from the row). The server derives `goal_node_id` from
the graph (at most one goal node) on every entry point, with a backfill for existing workflows.
Goal = conversion marker (deliberate; revisited with sequences' stop events).

**D11. Saves can't overwrite each other.** `current_version` is the version token: update,
activate and rollback require it and apply with one `UPDATE ... WHERE current_version = :v`; a
stale token -> 409 with the editor's unsaved changes kept on screen. Workflow write schemas
forbid `org_id`, `status`, `goal_node_id`, `created_by` (activation only through its endpoint).

**D12. One way to say "which user"**, replacing the notify / send / routing vocabularies:
`{"kind": "lead_owner" | "contact_owner" | "workflow_creator" | "user", "user_id"?}` registered
in the existing `recipients.register_resolver` registry; live, org-scoped read of the run's
record; membership-checked; unresolvable -> skip with a reason (no silent fallback).

**D13. Templates.** Pickers and the live-tier check use
`conversations.template_send_service.auto_send_blocker` (same set as Update Status); run-time
sends check the same rule for every channel, email included. *As built (step 14):* every
channel uses the availability half (`template_unavailable_reason` for the step's channel —
published, turned on, WhatsApp approved); only WhatsApp also uses the fill rule. Email / SMS steps
fill event values (`{{task.title}}`, `{{invoice.number}}` …) that the Update Status email fill
rule doesn't know, so applying it would skip the seeded workflows' sends.

**D14. Saved workflows with old steps are flagged, not converted** (user decision). "Needs
attention" on the workflows list = the live-tier validator's issues (cached per workflow,
refreshed on save and nightly) plus recent run skips with config reasons — so archived
templates, departed staff and deleted targets show up too. Paused workflows with issues can't
be re-activated until fixed; the reason is shown.

**D15. Webhook** (already SSRF-safe): `method: Literal["POST"]`; headers as key/value rows with
RFC token names; header values and the URL are redacted for users without `workflows.webhooks`
and stripped from export / clone. Secret store, signing and retries stay out (recorded).

**D16. Wait** always writes `delay_seconds` (bounded 1 min - 30 days); an existing Wait without
it is shown as what it does (1 minute) — no data migration (sequences may revisit).

**D17. Gallery / presets rewritten to canonical config** (Auto-Triage keeps Switch; Deal Won
switches from Slack to Notify user); installed copies in existing orgs are not rewritten
(user's call, SQL in the report).

**D18. Routing** pickers write `role_id:` / `users:` pools (fix `Role.org_id`; candidates always
intersected with the org's active members). Merging the four round-robin implementations is
recorded as a follow-up.

**Not doing (recorded):** territory / skill editors; FB / IG / Push resolvers; org-level Slack;
webhook secret store / signing / retries; merging routing implementations; pytest in CI
(recommended — contract tests only guard what someone runs).

### Benchmark (unsourced — no `PRODUCT_BRIEF.md`)
HubSpot custom actions and Zapier steps declare typed inputs on the server; editors render from
them; drafts save incomplete and only "turn on" is blocked, listing the issues; an issues badge
shows broken actions (including deleted assets). HubSpot evaluates branches on current record
values; offers static-list add / remove; Slack via the connected app. Zoho and Pipedrive pick
owners / stages / templates from pickers within the account. Our deliberate differences:
unavailable steps hidden rather than shown locked; old saved steps flagged for replacement, not
migrated; goal as an end-of-path marker.

---

## Cases

- **A and B edit the same workflow** → the second save gets 409 (D10).
- **Graph imported from another org** → foreign template / user / role / workflow ids fail D4 with the node named.
- **Workflow W1 enrolls into W2, then someone adds "enroll into W1" to W2** → refused at save (cycle).
- **Tag added by W1 triggers W2 which tags again …** → chain stops at depth 5.
- **Picked template later archived / switched to another channel** → run-time skip with reason; editor shows "(unavailable)".
- **Picked staff member leaves** → run-time skip / fallback; editor shows "(unavailable)".
- **Role renamed** → `role_id:` pools keep working.
- **Active workflow with an old `tag.add` step** → keeps running as today; list shows "Needs attention"; saving requires replacing it.
- **Paused workflow with an old step** → can't be activated until fixed; the reason is shown.
- **Rollback to a version with old steps** → refused with the node named (same as save).
- **Lead owner read for a task right after a routing step** → live read of the lead, not the trigger snapshot.
- **Wait saved before this change without `delay_seconds`** → shown as 1 minute (what it does); saving writes the shown value.
- **Two goal nodes** → save error.
- **Webhook step saved by someone without `workflows.webhooks`** → 403.
- **What is asserted by the caller?** Graph JSON is user input from canvas, import or API — D2 / D4 check it on every entry point; run time re-checks membership and templates.

---

## Tests (named before the code)

- Every registered available action has a config model (allowlist shrinks to empty by the last step).
- `validate_graph` rejects an unregistered type, an unavailable type, and an unknown config key — naming the node.
- Every gallery / preset graph passes `validate_graph` + config models.
- Foreign-org user / role / workflow / template / custom-field ids fail save; `role:Sales` existing in two orgs resolves only within the run's org.
- Enroll cycle A→B→A refused on save; self-enroll refused at run time; tag ping-pong stops at depth 5.
- Stale-version `PATCH /workflows/{id}` → 409.
- `goal_node_id` derived on create / update / import; two goals → 422.
- Conditions: the Automations builder in `events` dialect round-trips with `events/conditions.py`; a canvas trigger condition and If/else save and route `yes` / `else`.
- Routing `role_id:` pool assigns a member of that role in this org; `users:` pool skips non-members.
- Create task with `lead_owner` assigns the live owner and links the lead; appointment with a picked user runs; notify `user` reaches that user.
- Invoice step creates a draft with its lines (count, qty, tax); bad bounds rejected.
- Email / SMS step with a template of another channel or a draft → skipped with a reason.
- Webhook save without `workflows.webhooks` → 403.
- Frontend: `ng build`, eslint, prettier per step; manual checklist per step file.

---

## Steps

| # | Step | Main files |
|---|---|---|
| 1 | `ActionSpec` registry; two-tier `validate_graph` (all node types, no exemptions); per-step permission check on live saves; caller role passed through every entry point; `GET /workflows/action-types`; node `label` | `actions/__init__.py`, `graph.py`, `service.py`, `router.py`, `schemas.py`, tests |
| 2 | Delete placeholders; mark unavailable steps (with reasons); every gallery / preset graph passes the draft tier | `actions/*.py`, `action_contact_requirements.py`, `workflows/__init__.py`, tests |
| 3a | "Needs attention" (`live_issue`, in-memory live tier) on list + GET and as a list badge; palette driven by action-types (`ActionTypesStore`); one "This step can't run" panel; not-permitted warning | `service.py`, `schemas.py`, `router.py`, `action-types.store.ts` (new), `node-palette`, `node-editor`, `workflows-api.service.ts`, `workflows.page.html`, tests |
| 3b | Canonical step names in the canvas registry + editor dispatch (old names fall to the "can't run" panel); returning steps write the keys the engine reads; `label` and `__valid` out of `config` | `node-type-registry.ts`, `node-editor`, `canvas-state.service.ts`, `node.component`, canvas page, `tagging-editor`, `lifecycle-editor`, `enroll-editor`, `update-field-editor`, `analytics.py`, `service.py`, tests |
| 4a | Id kinds on config fields + `iter_org_refs`; live-tier org check in `graph_service.py` (one query per kind; DB part out of `graph.py`); send-to-user recipients only reach active members of the run's org | `actions/__init__.py`, `graph_service.py` (new), `graph.py`, `service.py`, `recipients.py`, users / workflows / templates DAL, tests |
| 4b | Import clears ids not found in the org (one query per kind) and lists what it cleared; `iter_org_refs` reads saved (raw) config | `actions/__init__.py`, `graph_service.py`, `service.py`, `router.py`, `schemas.py`, canvas page + API type, tests |
| 5 | Loop guard (`chain_depth` + migration) + enroll cycle check under org lock; A/B pairing goes through the go-live checks | `engine.py`, `models.py` + migration, `graph_service.py`, `data_access.py`, `service.py`, `router.py`, `lifecycle.py`, tests |
| 6a | Version token on update / activate / rollback (row lock, 409 `version_conflict`); canvas + list send it, keep edits on conflict; "Save & activate" activates the saved version | `schemas.py`, `service.py`, `data_access.py`, `exceptions.py`, `router.py`, canvas page, list page, API service, tests |
| 6b | Write schemas stop taking `status` / `goal_node_id`; server-derived `goal_node_id` (at most one goal) on every entry point + backfill; Auto-Triage down to one Goal step | `graph.py`, `graph_service.py`, `schemas.py`, `service.py`, `router.py`, `templates_gallery.py`, migration `0258`, API types, tests |
| 6c | `re_enrollment_rule` home (row only; trigger editor via canvas state; built-in triggers stop writing it). Wait half delivered by workflow-sequences step 4 | canvas state / page, `trigger-editor`, `seeds.py`, `templates_gallery.py`, `sequence_seeds.py`, tests |
| 7a | Shared condition builder (engine AST, `crm-mobile-select`) + `GET /workflows/condition-fields` (+ `/values`) reusing the Automations catalogue (D9 revised: reuse, not move); trigger filters use it | `shared/condition-builder/*` (new), `trigger-editor`, API service, workflows `router` / `service` / `schemas` / `exceptions`, tests |
| 7b | If/else on the shared builder (`branches` + `else`), branch checks see the current lead / contact, the canvas's old builder deleted | `branch-editor`, `node-type-registry`, `engine.py`, `flow_control.py`, canvas builder removal, tests |
| 8 | Switch with per-case exits (`BranchSwitchConfig`, exits from config via `outputsOf`, edges follow case renames); every branch exit must belong to a case; legacy display keys skipped by the config check | `switch-editor`, `node-type-registry`, `node.component`, `edge.component`, canvas page / state, `flow_control.py`, `graph.py`, tests |
| 9 | Assignment pickers (`GET /workflows/assignees`) + structured role / people pools (`PoolRoutingConfig`, `SpecificUserConfig`) + crash fix; only active members picked | `routing-editor`, `routing.py`, users DAL, `actions/__init__.py`, workflows `router` / `service` / `schemas`, canvas state, gallery, tests |
| 10 | Tags + static contact groups + enroll / remove workflow pickers; group steps implemented (`set_static_membership`), new id kind `contact_group` | `tagging-editor`, `enroll-editor`, `tagging.py`, `lifecycle.py`, contact-groups service / DAL / model, `graph_service.py`, canvas state, gallery, tests |
| 11 | User reference (D12): task, appointment, notify — one `UserRef` picker, resolved live to an active org member or the step skips with the reason; old saved shapes lifted on load | `recipients.py`, `records.py`, `flow_control.py`, `user-ref-picker` + three editors, canvas state, registry defaults, gallery, tests |
| 12 | Update field (field picker over the record's own + custom fields, type-aware value, checked against the company at live save) + Move lead stage (stage picker, lost reason); Auto-Triage stamp steps removed | `records.py`, `graph_service.py`, `service.py` / `router.py` (`record-fields`, `lead-stages`), leads / pipelines / custom-fields lookups, `update-field-editor`, `move-stage-editor`, canvas state, registry, gallery, tests |
| 13 | Invoice lines (dedicated bounded model, one transaction): `CreateInvoiceConfig` (1–20 lines), `create_draft(lines=…)` saves draft + lines in one commit; old keys lifted on load | `create-invoice-editor`, `records.py`, `billing/service.py`, canvas state, registry, tests |
| 14 | Sends: one template picker for email / WhatsApp / SMS (`send-template-picker`; WhatsApp + SMS editors merged into `send-phone-editor`); `SendEmailConfig` / `SendPhoneConfig`; `send_blocker` at live save and on every send | `send.py`, `graph_service.py`, `template_send_service.py`, templates DAL, `recipients.py`, `seeds.py`, editors, canvas state, tests |
| 15 | Webhook: `CallWebhookConfig` (POST, header rows, codes); `workflows.webhooks` (migration 0259, Owner/Admin) needed for any save touching a webhook; URL + header values hidden without it and stripped from export / clone | `webhook-editor`, `flow_control.py`, `permissions.py`, `role_templates.py`, migration, `service.py`, `router.py`, canvas state, tests |
| 16 | Gallery / presets canonical (Auto-Triage: real `source` switch, no score switch / Slack; Deal Won → Notify user); last models (wait, wait for event, A/B, goal, note, `NoSettings`) — no available step without a model; Mark converted fixed | `actions/__init__.py`, `flow_control.py`, `lifecycle.py`, `records.py`, `templates_gallery.py`, `seeds.py`, goal / lifecycle / note editors, canvas state, tests |

## Dependencies on other tracks
- `tasks/workflow-sequences` (on hold) — goes after this track; re-check its Wait migration,
  seed removals / upgrades, run subject and stop-event decisions against D2, D10, D16, D17.
- `tasks/variables-unification` step 9 — taken over for every editor this track rewrites.
- `tasks/update-status-refresh` / `follow-up-auto-send` — `auto_send_blocker` reused (D13).
- `tasks/auto-keys` — custom-field keys are hidden and never reused (update-field picker, D4).
- `tasks/workflow-safety` — done; its Slack and webhook stop-gaps are the base for D7 / D14.
- `tasks/whatsapp-assignment-scope` — `filter_active_member_uuids` reused by D4 / D11.
