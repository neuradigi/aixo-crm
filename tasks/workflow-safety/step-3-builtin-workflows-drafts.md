# Step 3 — Built-in workflows install as drafts

## Goal

A new org gets no workflow that starts running on its own; the three former "system default"
workflows are ordinary, archivable drafts.

## Scope

1. `workflows/templates_gallery.py`: drop the `auto_activate` / `is_system_default` fields and
   their use on Auto-Triage, Deal Won Alert, Daily Digest; honest descriptions.
2. `workflows/seeds.py`: always `draft`, `is_system_default=False`.
3. `workflows/service.py`: archive-lock note now describes legacy rows only.

## Tests

`tests/workflows/test_system_default.py`: every seed installs as an unprotected draft · a new
org's three former defaults are drafts · Auto-Triage archives · a legacy flagged row still
refuses archive · Auto-Triage graph structure unchanged.
