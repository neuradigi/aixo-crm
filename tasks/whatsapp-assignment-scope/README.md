# WhatsApp assignment stays inside the company

**Goal:** a WhatsApp conversation can only ever be auto-assigned to an active staff member of
the conversation's own organization.

**Why (security):** the team-based strategy picks "a random active member" with **no org
filter** (`API/src/app/core/integrations/whatsapp/assignment_engine.py:253-285`), so org A's
customer chat can be assigned to a user of org B. Every other strategy filters candidates
only by `User.is_active` (`_active_user_ids`, `:74-96`), and the keyword action
`assign_to_user` (`keyword_engine.py:340-353`) assigns any UUID it is given — neither checks
org membership. `tbl_organization_members` is not `TenantScoped` and has no RLS, so nothing
below the code catches it.

There is no teams concept anywhere in the backend (no model, no table); `team_id` is a
placeholder the engine ignores.

---

## Current state (verified 2026-12-01)

| Path | Org check today |
|---|---|
| `team_based` (`_pick_team_based`) | **None** — any active member of any org |
| `round_robin`, `load_balanced`, `tag_based` → `_active_user_ids` | **None** — only `User.is_active` |
| keyword `assign_to_user` | **None** — any UUID |
| `AssignmentRuleUpsert` (`whatsapp/schemas.py:384-446`) | Validates UUID shape only; accepts `team_based` |
| `AssignmentRuleRead.strategy` | `str` — reads any stored value |
| Rule editor (`APP/.../whatsapp/automation/assignment-rule-editor.component.ts:101,195-209`) | "Team-based" button + free-text "team UUID" |

Reusable reads: `conversations.data_access.list_active_member_uuids(org_id)` (active members'
legacy UUIDs) and `contacts.data_access.is_user_active_member_of_org(user_uuid, org_id)`.

---

## Decisions

**D1. One org filter for every strategy.** A new `_eligible_user_ids(session, org_id,
candidate_ids)` keeps only candidates that are active members of the rule's org
(`list_active_member_uuids`) **and** have an active login (the existing `_active_user_ids`).
`round_robin`, `load_balanced` and `tag_based` call it instead of `_active_user_ids`.
`org_id` comes from the rule row (`TenantScoped`), never from a client.

**D2. Team-based is retired, not deleted.** No teams exist, so:
- `AssignmentRuleUpsert` no longer accepts `team_based` (new or edited rules get a 422).
- Existing `team_based` rules keep running, but pick only from the rule's own org's active
  members — what the strategy's docstring always claimed.
- The DB enum value stays (no migration); `AssignmentRuleRead.strategy` is already `str`, so
  existing rules still list.

**D3. Keyword `assign_to_user` checks membership.** It assigns only when the configured user
is an active member of the conversation's org (`is_user_active_member_of_org`); otherwise it
leaves the conversation unassigned and logs a warning.

**D4. Editor.** The "Team-based" button and the team-UUID input are removed. Opening an
existing team-based rule shows: "Team-based assignment is no longer available. Pick another
strategy to save this rule."

**D5. No save-time membership validation.** The editor already offers only the org's staff
(checkbox list / dropdowns from `StaffApiService`); D1/D3 enforce the boundary at the only
place it matters — when a user is actually assigned. Rejecting foreign IDs on save is a
follow-up nicety, not the security fix.

Benchmark: not applicable (security fix). Inbox tools (Intercom, Wati, Respond.io) assign only
to teammates of the same workspace — **unsourced**.

---

## Cases

- **Rule lists a user from another org** (hand-edited API call, or a user who left and joined another org) → never picked.
- **Staff member deactivated** (membership or login) → skipped, as today.
- **Team-based rule in an org whose members are all inactive** → no pick; the next rule runs.
- **Admin edits an existing team-based rule** → must pick another strategy; saving `team_based` is 422.
- **Keyword rule points at a user from another org** → conversation stays unassigned; warning logged.
- **Two webhooks for the same org at once** → unchanged (round-robin row lock).
- **What is asserted by the caller?** Nothing new: org comes from the rule / conversation row.

---

## Tests (named before the code)

- Team-based: with active members in org A and org B, 30 picks for an org-A rule return only org-A members.
- Round-robin whose `eligible_user_ids` mixes an org-B user and an org-A user → only the org-A user is ever picked.
- Tag-based mapping a matching tag to an org-B user → no pick.
- Keyword `assign_to_user` with an org-B user → `assigned_to_id` unchanged; with an org-A member → set.
- `AssignmentRuleUpsert(strategy="team_based", …)` → `ValidationError`; `AssignmentRuleRead` of a stored team-based row still serializes.
- Frontend: `ng build`, eslint, prettier pass; manual — no Team-based button; an existing team-based rule shows the notice.

---

## Steps

| # | Step | Files |
|---|---|---|
| 1 | Org-scoped picks + retire team-based + keyword membership check + editor | `assignment_engine.py`, `keyword_engine.py`, `whatsapp/schemas.py`, `tests/test_assignment_engine.py`, 1 new test file, `assignment-rule-editor.component.ts`, `whatsapp-automation-api.service.ts` |
