# Steps 11 + 12 — Ready-made sequences; existing orgs' untouched seeds upgraded

Done as one step at the owner's request (2026-12-01). O2 = (a).

## Goal

New orgs get four sequences that work out of the box (real waits at 10:00 org time, email templates
wired, stop rules set) and can be turned on in one click. Existing orgs' untouched placeholder copies
of those four are upgraded in place; nothing an owner edited or ran is changed.

## Scope

Step 11
1. `workflows/sequence_seeds.py` (new, pure): 12 vertical-agnostic email templates (`seed_key`,
   name, subject, body, category) and 4 sequences — New Customer Welcome (invoice paid; 1 h, then
   days 1 / 3 / 7 / 30 at 10:00), New Lead Nurture (lead created, not bulk import; days 1 / 3 / 7;
   stops on won / lost / replied / meeting booked), Stale Lead Recovery (lead stale 30 d; days
   60 / 90; stops on won / lost / replied / worked on), Invoice Payment Reminders (invoice overdue
   7 d, re-enrol never, transactional; days 14 / 30; stops on paid). `build_graph`,
   `free_name`, `template_variables`.
2. Migration `0256_template_seed_key`: `tbl_message_templates.seed_key` + unique `(org_id,
   seed_key)` where set. Model + DAL (`list_by_seed_keys`, `list_names_lower`).
3. `workflows/seeds.py`: `seed_sequence_templates` (found by key, inserted published, never
   adopting a same-named template); `install_seeded_workflows` wires the sequences to them and sets
   stop rules.
4. `templates_gallery.py`: catalogue = Auto-Triage, the 4 sequences, Deal Won Alert. Removed:
   Quote Follow-Up, Quote Thank-You, Walk-In Follow-Up, Birthday, Re-engagement, Repeat Purchase,
   Feedback + Review, Team Onboarding, Daily Digest. Cloning a sequence uses the org's seeded
   templates and stop rules.

Step 12
5. Migration `0257_upgrade_sequence_seeds`: per existing org, untouched copies (draft, version 1,
   never ran, a send step without a template) of the four old seeds → new graph + templates + stop
   rules + rules / flags / description, new name unless taken, version-2 row. Downgrade no-op.

Not done (follow-ups in the README): activation warning when the org has no email sender.

## Tests

None new (owner). Gallery / seeder tests updated for the 6-entry catalogue (removed entry ids,
presets installed alongside) — `test_gallery_clone.py` + `test_seeds.py`: 11 pass. All four
sequences pass the live tier. Migrations verified: `0256` up / down / up; `0257` up (dev DB: 12
untouched seeds in 3 orgs upgraded, 36 templates seeded, all 36 email steps wired to same-org
templates), down (no-op), up again (0 upgraded — safe to re-run). Ruff clean.

## SQL for the owner (O2 = a) — old placeholder seeds left in existing orgs

```sql
SELECT o.name AS org, w.name AS workflow, w.status, w.current_version,
       (SELECT count(*) FROM tbl_workflow_runs r WHERE r.workflow_id = w.id) AS runs
  FROM tbl_workflows w
  JOIN tbl_organizations o ON o.id = w.org_id
 WHERE w.name IN (
   'Quote Follow-Up (3-touch)', 'Quote Accepted Thank-You',
   'Post-Purchase Feedback + Review Request', 'Birthday + Anniversary Greetings',
   'Re-engagement (inactive 90+ days)', 'Repeat-Purchase Nurture', 'Walk-In Follow-Up',
   'New Team Member Onboarding', 'Daily Digest to Sales Manager'
 )
 ORDER BY o.name, w.name;
```
