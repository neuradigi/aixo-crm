# Step 4 — Update Status form in three sections

## Goal

The modal reads top to bottom in the order a rep works: status, next follow-up, contact.

## Scope

1. Sections **Status** (Status*, Lost reason + detail, Remarks) → **Next follow-up** (date/time,
   type, **Assigned to** = the existing owner control, auto-send panel) → **Contact** (name,
   phone, email, tags; a read-only details card — name, number, email, source, tags as chips —
   with Edit / Hide switching to the fields; shared-contact note inside).
2. Contact auto-expands and focuses the first invalid field on submit.
3. Header "Update status" + lead name; button "Save update"; AIXO `.field/.input/.textarea`
   classes; helper text trimmed to the mistake-preventing ones.
4. Won/Lost: auto-send panel replaced by the closed-lead note; the auto-send pick is left out of
   the payload but kept in view state.
5. No change to form controls, validators, or the submit payload for an open lead.

## Tests

Section order and Assigned-to placement · Contact collapsed with summary · invalid contact field
expands it on submit · "Save update" label · Won/Lost note shown, payload omits the auto-send,
pick restored when the stage returns to open · existing payload specs pass unchanged.
