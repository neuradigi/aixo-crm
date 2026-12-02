# Step 11 — Pick the person: task, appointment, notify

## Goal

Create task, Create appointment and Notify user pick their person from one picker that saves the
D12 user reference, and the engine reads it the same way for all three. If nobody can be found
when the step runs, the step is skipped with the reason instead of falling back to someone else.

## Scope

1. The user reference (`recipients.UserRef`, D12):
   `{"kind": "lead_owner" | "contact_owner" | "workflow_creator" | "user", "user_id"?}`.
   `kind: "user"` needs `user_id` (a `UserId`, checked against the org at live save, step 4a).
   `resolve_user_ref` looks the person up when the step runs and returns them only if they are
   an active member of the run's org. Otherwise it returns a reason: `no_user_picked`,
   `workflow_has_no_creator`, `no_lead`, `lead_has_no_owner`, `no_contact`,
   `contact_has_no_owner` or `not_an_active_member`.
2. Engine contracts:
   - `CreateTaskConfig`: title, description, `due_in_days` (0..365),
     `priority` (`low` / `med` / `high`), `related_to` (`lead` / `contact` / none) and
     `assignee` (optional `UserRef`; with nobody picked the task stays unassigned).
   - `CreateAppointmentConfig`: title, purpose, location, `start_in_hours` (1..2160),
     `duration_min` (5..1440) and `assignee` (a required `UserRef`, because an appointment
     needs someone).
   - `NotifyUserConfig`: `recipient` (`UserRef`), title (1..200) and body (≤2000).
3. Handlers:
   - Task: a picked person who can't be found skips the step (`target_not_found` with the
     reason). A task with no linked record saves no related type.
   - Appointment: with nobody, the step is skipped with the reason.
   - Notify: with nobody, the step is skipped with the reason. Before this step, notify sent to
     any user id it was given, even someone from another org.
   - Older saved steps still run: the bare `assignee_user_id` / `assigned_to_id`, the
     appointment `delay_days`, and notify's string recipients (`workflow_owner`,
     `lead_owner`, `specific_user` + `user_id`).
4. Canvas:
   - New `app-user-ref-picker`, built on `crm-mobile-select`. It offers "From the record"
     (lead owner / contact owner / workflow creator) and "People" (the company's active members,
     from `GET /workflows/assignees`, loaded once per session). Task also offers "Nobody".
     A picked person who has left the team is named and blocks going live.
   - Rewritten editors:
     - Task: title, description, assign to, due in days, priority, link to.
     - Appointment: title, with, starts in hours, duration, location.
     - Notify: who, title, body.
   - New steps start with the lead owner picked.
   - Loading a graph converts the old saved shapes, so they open correctly:
     - user strings (`'lead.owner'`, `'contact.assigned_to'`, `'workflow.owner'`,
       `'specific_user'` + `user_id`),
     - the bare id keys,
     - the appointment's `schedule_in_hours` / `delay_days` / `duration_minutes`.
5. Lead Auto-Triage:
   - Its task saved `assigned_to_id`, `due_in_hours` and `priority: "normal"`, which the
     engine never read. It now assigns the lead owner, links the lead, is due in one day and
     has normal priority.
   - Its notify step goes to the lead owner.

## Tests

Backend tests are written but **not run yet**. The user will run them in the later full
regression.

- `test_user_ref.py`:
  - each kind finds a member;
  - with nobody to pick, nothing is picked and the reason is given;
  - a task for the lead owner is assigned and linked;
  - an appointment with a picked person is booked;
  - an appointment with nobody is skipped with the reason;
  - the steps go live once complete;
  - old or half-picked users are refused.
- `test_flow_control.py`:
  - the specific-user notify uses a real member;
  - someone outside the org is skipped as `not_an_active_member`.
- Frontend: `ng build`, eslint and prettier are clean.
- Manual:
  - Create task → Assign to "Lead owner" → turn on → the new lead's task goes to its owner.
  - Notify → pick a person → they get the notification.
  - Appointment with nobody picked can't go live.
