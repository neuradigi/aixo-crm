# Step 11 — Editor shows version and last-updated date

## Goal

Nothing the old list showed is lost: the template editor shows the version number and when the
template was last updated.

## Scope

1. `template-editor.page.html/.ts` metadata bar — add `v{current_version}`; show "Updated
   <date>" always (with "by <name>" only when the last editor differs from the creator, as
   today).

## Tests

Editor shows `v3` for a template at version 3 · shows "Updated <date>" when the creator made the
last edit · still shows "by <name>" when someone else did.
