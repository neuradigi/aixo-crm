# Step 6c — The re-enrolment rule lives on the workflow

## Goal

The "Re-enrolment rule" shown in the trigger editor is the one the engine applies.

The Wait half of the planned 6c (always write `delay_seconds`, 1 minute - 30 days, old Waits shown
as 1 minute) was delivered by `tasks/workflow-sequences` step 4.

## Scope

1. Canvas state holds the workflow's `re_enrollment_rule` (loaded from the workflow, default
   `once` for a new one; `setReEnrollmentRule` marks the canvas unsaved), next to the stop rules.
2. The trigger editor reads and changes it there instead of writing
   `config.re_enrollment_rule` into the trigger step (which the engine never read).
3. Save and create send it with the workflow.
4. Loading a graph drops a legacy `config.re_enrollment_rule` from the trigger step, so the next
   save removes it.
5. Built-in graphs (gallery, ready-made sequences, presets) no longer write it into the trigger
   step; their workflow rows already carry it.

No data migration: what runs (the workflow row) doesn't change. To list workflows whose trigger
step showed a different rule than the one that ran:

```sql
SELECT w.org_id, w.id, w.name, w.re_enrollment_rule, n -> 'config' ->> 're_enrollment_rule' AS shown
FROM tbl_workflows w, jsonb_array_elements(w.graph -> 'nodes') n
WHERE n ->> 'type' LIKE 'trigger%'
  AND n -> 'config' ? 're_enrollment_rule'
  AND n -> 'config' ->> 're_enrollment_rule' <> w.re_enrollment_rule::text;
```

## Tests

`test_goal_and_reenrollment.py::test_built_in_triggers_leave_the_re_enrol_rule_to_the_workflow` ·
`ng build`, eslint, prettier · manual: change the rule in the trigger editor → the canvas shows
unsaved → save → reload shows the new rule; an old workflow whose trigger held a rule shows the
workflow's rule.
