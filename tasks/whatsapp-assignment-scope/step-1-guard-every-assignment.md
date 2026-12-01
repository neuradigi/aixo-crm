# Step 1 — Guard every conversation assignment

## Goal

No path can hand a conversation to a user who isn't an active staff member (active
membership + active login) of the conversation's own organization.

## Scope

1. `users/data_access.py`: `filter_active_member_uuids(session, *, org_id, user_uuids)`.
2. `conversations/service.py`: `eligible_assignees(...)` wrapper; `PATCH` rejects an
   ineligible `assigned_to_id` with 422.
3. `integrations/whatsapp/assignment_engine.py`: all strategies pick via `eligible_assignees`
   with `conversation.org_id`; explicit org filter on the rule query and `_load_counts`;
   `_active_user_ids` removed.
4. `integrations/whatsapp/keyword_engine.py`: `assign_to_user` checks eligibility.
5. `chatbots/nodes/handoff_to_human.py`: only eligible candidates.
6. `email/mailgun/ingest_forwarded.py`: default assignee only if eligible.

## Tests

As README "Tests". Report includes production SQL to find / unassign conversations assigned
outside their org.
