# Conversations are only ever assigned inside their own company

**Goal:** a conversation (any channel) can only be handed to an active staff member of the
conversation's own organization — by any path.

**Why (security):** nothing checks org membership before a conversation is handed to a
third-party user, so org A's customer chat can be assigned to a user of org B. Once that
happens, every later inbound message (first 160 chars) is pushed to that user through
`notify` (`conversations/service.py:1258-1269`, `ai_assistants/dispatch.py:293-307`) — a
content leak, not just a wrong owner field. `tbl_organization_members` is not
`TenantScoped` and has no RLS, so nothing below the code catches it.

---

## Current state (verified 2026-12-01)

| Path that writes `Conversation.assigned_to_id` with a third-party user | Org check today |
|---|---|
| WhatsApp rules, `team_based` (`integrations/whatsapp/assignment_engine.py:253-285`) | **None** — any active member of any org |
| WhatsApp rules, `round_robin` / `load_balanced` / `tag_based` (`_active_user_ids`, `:74-96`) | **None** — only `User.is_active` |
| WhatsApp rule loading (`dispatch_assignment`, `:308-321`) and `_load_counts` (`:111-122`) | No explicit `org_id` filter — relies on the ambient request context |
| Keyword action `assign_to_user` (`keyword_engine.py:340-356`) | **None** — any UUID |
| Chatbot `handoff_to_human` (`chatbots/nodes/handoff_to_human.py:48-80`) | **None** — configured `user_id` or `random.choice(team_ids)` |
| Manual `PATCH /conversations/{id}` (`conversations/service.py:1990-2016`; `ensure_can_assign_conversation` says "the transfer target can be anyone") | **None** |
| Forwarded-email default assignee (`email/mailgun/ingest_forwarded.py:299-302`) | **None** |
| Bulk assign (`conversations/service.py:2085-2093`) | Checks membership ✓ |
| Self-assign on reply / take-over (`:594`, `:738`, `:1050`, `:2556`) | Assignee is the signed-in caller ✓ |

Local dev DB (2026-12-01): 0 conversations assigned outside their org; 0 WhatsApp assignment rules.

---

## Decisions

**D1. One eligibility check.** New `users.data_access.filter_active_member_uuids(session, *,
org_id, user_uuids)` — one query joining `User` + `OrganizationMember`: active membership in
`org_id` **and** active login, `legacy_uuid IN (...)`, input order kept. The users module owns
membership, so the check lives there.

**D2. One conversation-side policy.** New `conversations.service.eligible_assignees(session, *,
org_id, user_uuids)` wraps D1. Every third-party assignment path above calls it with the
**conversation's** `org_id` (never the rule's, never the request's).

**D3. Each path:**
- WhatsApp engine: every strategy picks only from `eligible_assignees(conv.org_id, …)`; the
  rule query and `_load_counts` get an explicit `org_id == conversation.org_id` filter.
  `team_based` picks from the org's own eligible members (behaviour otherwise unchanged in
  this step — its future is Step 2).
- Keyword `assign_to_user`, chatbot hand-off, forwarded-email default assignee: assign only
  when the configured user is eligible; otherwise leave the conversation unassigned (the
  WhatsApp rules engine then runs as usual) and log the rule/node id + user id only — never
  the message text or phone number.
- Manual `PATCH`: a non-null `assigned_to_id` that isn't eligible → 422 "The selected
  assignee is not an active member of this organisation." (same text as bulk assign).

**D4. Existing bad data is the user's call.** No automatic migration: the report gives SQL to
find conversations assigned outside their org and to unassign them (plus stray notification
rows), to run on production after review.

**Deferred to Step 2 (optional, after the workflow-builder track):** save-time rejection of
foreign user IDs in rules / keyword / chatbot configs; replacing `team_based` with "everyone
in the company, taking turns"; rule editor and list-toggle changes.

**Not doing (recorded):** composite FK `(org_id, assigned_to_id)` — members are keyed by the
bigint login id, so no `(org_id, legacy_uuid)` unique pair exists to reference; role/permission
filtering of candidates; a membership check inside `notify` (touches every notification —
separate change); merging the six routing mechanisms; offboarding transfer of conversations.

Benchmark: inbox tools (Intercom, Wati, Respond.io) assign only to members of the same
workspace — **unsourced**. Here a user can belong to several orgs, so the boundary must be
enforced explicitly.

---

## Cases

- **Rule / keyword / bot config names a user of another org** → never assigned.
- **User left org A and joined org B** → never newly assigned in A.
- **Membership active but login disabled**, or the reverse → not eligible.
- **Rules of org B exist and no request context is set** → never applied to an org-A conversation (explicit filter).
- **Keyword assignment refused** → conversation unassigned; the rules engine runs next.
- **Admin transfers a chat to someone outside the org** → 422, nothing changes.
- **Two webhooks for the same org at once** → unchanged (round-robin row lock).
- **What is asserted by the caller?** Nothing: the org always comes from the conversation row.

---

## Tests (named before the code)

- `filter_active_member_uuids` keeps only active members with active logins of the given org, in input order.
- Round-robin whose list mixes an org-B user and an org-A user → only the org-A user is picked.
- Load-balanced with only an org-B user → no pick.
- Tag-based mapping to an org-B user → no pick.
- Team-based → the candidate set is exactly org A's eligible members (random choice patched).
- An enabled org-B rule never fires on an org-A conversation, with no request context set.
- Keyword `assign_to_user` with an org-B user → unassigned; with an org-A member → assigned.
- Chatbot hand-off to an org-B user → unassigned.
- `PATCH /conversations/{id}` to an org-B user → 422; to an org-A member → 200.

---

## Steps

| # | Step | Files |
|---|---|---|
| 1 | Eligibility check + every assignment path guarded + explicit org filters | `users/data_access.py`, `conversations/service.py`, `integrations/whatsapp/assignment_engine.py`, `integrations/whatsapp/keyword_engine.py`, `chatbots/nodes/handoff_to_human.py`, `email/mailgun/ingest_forwarded.py`, 1 new test file |
| 2 | (Optional, later) save-time validation, "everyone taking turns" strategy, editor + list toggle | TBD |
