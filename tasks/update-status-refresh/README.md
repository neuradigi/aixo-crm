# Update Status refresh — clearer form, only sendable auto-send templates

Owner request (2026-11-30), after the first live follow-up auto-send test:

- The auto-send template list offered a WhatsApp template with a numbered `{{1}}` slot. The
  preview showed the raw `{{1}}`, saving was allowed, and the sweep then skipped the send with
  `template_variables_missing`. "Show only the templates that can be sent."
- "The template list looks bad" — it is a bare list of names.
- "Improve the overall form" — the Update Status modal.

Why it surfaced now: the WhatsApp template sync (2026-11-30, `templates.service.reconcile_whatsapp_library`)
imports templates authored in WhatsApp Manager into the central library. Those use Meta's
numbered slots (`{{1}}`); templates authored in our editor use named CRM variables.

> **Revised 2026-11-30** after the Part C gate (Attacker · Architect · Absence). Owner accepted
> every fix and chose **hide** for templates auto-send can't fill (slot mapping deferred).
> Reviewer points rejected after checking the code are listed under *Disagreements*.

## What exists today

| Concept | Shape | Cite |
|---|---|---|
| Update Status modal | One flat 2-column grid: Name, WhatsApp number, Email, Contact tags, Source (read-only), Owner, Status*, Remarks, Lost reason (+detail), Next follow-up, Follow-up type, Auto-send picker; then the follow-up history panel. Title "Update Status", button "Update Profile". Ad-hoc Tailwind inputs, long helper text | [`update-status-modal.component.html`](../../APP/src/app/features/user/core/leads/update-status-modal.component.html), [`.ts`](../../APP/src/app/features/user/core/leads/update-status-modal.component.ts) |
| Submit | `POST /leads/{id}/log-update`, one transaction: contact basics + tags (422 `contact_shared` when the contact is on >1 lead), owner change (router requires `leads.reassign`) **before** the follow-up task is inserted with `assigned_to_id = lead.assigned_to_id`, stage, note, auto-send | [`leads/service.py:1862`](../../API/src/app/core/leads/service.py#L1862), [`leads/schemas.py:185`](../../API/src/app/core/leads/schemas.py#L185) (due-time bounds) |
| Auto-send sender | the follow-up task's assignee: mailbox, `conversations.write` check, "sent by" | [`auto_send/service.py:190`](../../API/src/app/core/leads/auto_send/service.py#L190), [`sweep_service.py:220`](../../API/src/app/core/leads/auto_send/sweep_service.py#L220) |
| Auto-send picker | `crm-mobile-select` of `{value: id, label: name}`; filled preview after a pick; "can't send" message reads the **saved** contact, not the form | [`follow-up-auto-send-picker.component.ts`](../../APP/src/app/features/user/core/leads/follow-up-auto-send-picker.component.ts) |
| Shared controls | `crm-mobile-select` option `{value, label, group?}`, text rendered by interpolation; `crm-mobile-datetime` (~15 consumers) | [`mobile-select.component.ts:41`](../../APP/src/app/features/user/core/shared/forms/mobile-select.component.ts#L41) |
| Design-system classes | `.field .field-label .field-hint .field-error .input .textarea .chip .chip-active .card .badge .btn-*` | [`styles/aixo-components.scss`](../../APP/src/styles/aixo-components.scss) |
| Auto-send template check | `template_unavailable_reason`: published + active + (WA) approved. No fill check. Used **only** by auto-send (scheduling, sweep send) | [`template_send_service.py:92`](../../API/src/app/core/conversations/template_send_service.py#L92) |
| What WhatsApp auto-send fills | `named_variable_data`: `contact.{id,first_name,last_name,full_name,email,phone,source,custom_data.*}`, `org.{name,support_email}`. Anything else falls back to the literal "Customer". Numbered slots are never filled | [`conversations/service.py:780`](../../API/src/app/core/conversations/service.py#L780), [`meta_variables.py:242`](../../API/src/app/core/integrations/whatsapp/meta_variables.py#L242) |
| What email auto-send fills | `build_context`: `contact.*`, `user.*`, `sender.*`, `org.{name,support_email}`, `lead.{id,title,value,status,source,custom_data.*}`; strict renderer → `render_failed`. Seeded templates use `invoice.*`, `task.*`, `appointment.*` and are offered today | [`templates/render.py:38`](../../API/src/app/core/templates/render.py#L38) |
| WA extension row after a sync | `body`, `header_*`, `variable_count` overwritten from **Meta's numbered copy**; buttons / media / format not stored. The named form lives only on the central `body_text` | [`integrations/whatsapp/templates.py`](../../API/src/app/core/integrations/whatsapp/templates.py) |
| Reason texts | backend `REASON_TEXT` (timeline, bell) and frontend badge `REASON_TEXT` | [`sweep_service.py:74`](../../API/src/app/core/leads/auto_send/sweep_service.py#L74), [`auto-send-badge.component.ts:22`](../../APP/src/app/features/user/core/leads/auto-send-badge.component.ts#L22) |

## Decisions

1. **One rule: "every placeholder can be filled from what auto-send knows" — both channels.**
   - **WhatsApp** — refused when any of: a numbered slot in the central body; a named variable
     outside the WhatsApp fill set (constant kept next to `named_variable_data`); Meta's copy
     expects a different number of body slots than the named body supplies; a media header or a
     text header with a variable (the send path can't fill header slots reliably); a button other
     than quick-reply / phone / static URL (dynamic URL, copy-code, OTP, flow, catalog…); any
     component other than header / body / footer / buttons (carousel, limited-time offer…).
     A pure function in `integrations/whatsapp/meta_variables.py` (which owns named↔numbered
     conversion) decides; it reads the **central body** for the named form and **Meta's stored
     copy** for what Meta expects.
   - **Email** — refused when a referenced path is outside the `build_context` set (constant
     kept next to `build_context`); `custom_data.*` paths count as fillable (per-contact gaps
     stay a preview `problem`, as today).
   - One async entry point `auto_send_blocker(session, org_id, template)` in
     `template_send_service.py` = today's status checks + the fill rule → code
     `template_needs_values`. Used by scheduling, the sweep's send, the preview `problem`, and
     the template list flag, so all four agree by construction.
2. **Store Meta's copy.** The sync writes Meta's raw `components` to a new nullable
   `tbl_whatsapp_templates.meta_components` (JSONB). NULL until the next sync; the rule then
   falls back to our authored `body_components` + header columns. Run *Sync templates* once
   after deploy so buttons are known.
3. **Hide, don't grey out** (owner, 2026-11-30). The auto-send list shows only templates the rule
   allows, plus one line: "N templates hidden — they have fields auto-send can't fill." Empty
   state when all are hidden. This **deliberately deviates** from WhatsApp tools (Wati, Interakt,
   Respond.io — unsourced) and from our own Campaigns, which map each `{{n}}` to a contact field
   or fixed value (`TemplateVariableBinding`). Follow-up track: per-template slot mapping reusing
   `TemplateVariableBinding`.
4. **List flag.** `TemplateRead.auto_send_ready: bool | None` + `auto_send_blocker: str | None`
   — computed output only (never stored, never in create/update schemas), filled on list **and**
   single GET/create/update. `auto_send_ready = None` means "not worked out on this response" (the
   status-transition endpoints) or a channel auto-send doesn't use, so a missing value can never
   read as "ready". The list joins the whole WA extension row it already joined for
   `rejection_reason`; no extra read. Computed only for WhatsApp / email.
5. **Errors keep the existing pattern.** Scheduling refuses with
   `auto_send_template_unavailable` + `reason=template_needs_values` and a specific message. The
   sweep's new skip reason gets text in **both** backend `REASON_TEXT` and the frontend badge.
6. **Rich option rows** — `MobileSelectOption` gains an optional `description` line (muted,
   one line, interpolation only — never `innerHTML`). Template rows: name, then
   `Marketing · en · <first line of body_text>` (plain text; never `body_html`).
7. **Picker reads the live form.** The "add a phone / email" check uses the form's current
   phone/email, so typing a number unblocks auto-send before saving (log-update applies contact
   edits before staging the auto-send).
8. **The form follows the rep's job — three sections:**
   1. **Status** — Status*, Lost reason (+detail) when Lost, Remarks.
   2. **Next follow-up** — date/time (+ quick picks), type as icon chips, **Assigned to** (the
      lead owner, moved here because it decides who does the follow-up and who the
      auto-message is sent from; same control, same `leads.reassign` rule), auto-send panel.
   3. **Contact** — name, phone, email, tags; shown as a read-only details card (name, number,
      email, source, tags as chips) with **Edit / Hide** switching to the fields. Auto-expands
      when a field in it is invalid. *(Revised 2026-11-30 on owner review: a one-line summary
      was too cramped.)*

   In Next follow-up the fields stack one per row (When with its quick picks, Type chips,
   Assigned to) so the four quick picks sit on one line. The follow-up history card is set apart
   by a divider.

   History panel unchanged at the bottom. Header "Update status" + lead name. Button
   **"Save update"**. AIXO `.field/.input/.textarea` classes. Helper text only where it prevents
   a mistake. No change to controls, validators or submit payload.
9. **Closed lead.** When Status is Won/Lost the auto-send panel is replaced by "Auto-messages
   can't be scheduled on a closed lead" and the pick is **left out of the payload** (kept in view
   state, so switching back to an open status restores it). Won/Lost uses the modal's existing
   `stageIsWon/stageIsLost` — the same stage flags the server checks.
10. **Quick picks on the shared date control.** `crm-mobile-datetime` gains an optional
    `presets` input (`In 2 h`, `Tomorrow 10:00`, `In 3 days`, `Next week`), clamped to the
    control's `min`; other consumers can opt in later.
11. **"Add a phone number"** in the auto-send panel expands the Contact section and focuses the
    phone field; when the contact is shared (fields locked) it shows the existing "edit from the
    contacts page" link instead.
12. **Benchmarks — unsourced** (no `PRODUCT_BRIEF.md`): HubSpot logs the activity then offers
    "create a follow-up task in N days" presets; Pipedrive schedules the next activity with
    type icon buttons and quick dates; Zoho CRM splits "close activity" and "schedule follow-up".
    We keep one modal (existing owner decision) and adopt the shared type icons and quick dates.

### Disagreements (reviewer points not taken, after checking the code)

- *Server must refuse contact edits on shared contacts / owner change without permission* —
  already enforced (`contact_shared` 422; `leads.reassign` on the router).
- *Preview IDOR* — the preview loads the lead through `_load_visible_lead`.
- *Follow-up time bounds only in the browser* — `NextFollowUpSpec._bound_due_at` and
  `stage_auto_send` enforce them.
- *Stored XSS via the description line* — the dropdown renders by interpolation; Decision 6 pins
  that with a spec. No server-side snippet field needed.
- *The shared check is used by inbox / campaigns / workflows* — it is used only by auto-send.
- *A blank named variable fails the send* — blanks fall back to "Customer"; unknown paths are
  now caught by Decision 1.

### Deferred (named follow-ups, not this track)

- Per-template slot mapping so `{{n}}` templates become auto-sendable (Decision 3).
- Workflow `send.whatsapp` action and its editor list numbered-slot templates and fail the same
  way — apply `auto_send_blocker`'s fill rule there.
- Closing the open follow-up that prompted the update ("mark done + schedule next").
- Contact fields following the org's standard-field settings (`contact-form-modal`).
- Pending auto-sends whose template becomes unfillable are skipped at send time with a bell
  (today's behaviour), not cancelled early.

## Cases

- **Template changes after scheduling.** A schedules with template T; T is edited in WhatsApp
  Manager to add `{{1}}` and synced. The sweep's re-check → skipped `template_needs_values`,
  timeline + bell with the new text.
- **Already-scheduled rows** on an unfillable template (created before this track) are skipped
  with the new reason. `reason` is `String(64)`, no enum — no migration for it.
- **List goes stale.** A template already in the open modal's list is changed by a sync to need
  values; the rep picks it → scheduling refuses, message under the picker, the rest of the form
  stays as typed (the save is one transaction; nothing was written).
- **Legacy synced rows** (no `meta_components` yet): numbered body slots are still caught from the
  central body; buttons become known after the next sync.
- **Editor template linked by name to a Meta template with a different slot count** — refused
  (slot-count check).
- **Named Meta parameters** (`{{customer_name}}`) — not a CRM path → refused.
- **Inbox picker unchanged** — still lists numbered-slot templates and asks for values.
- **Collapsed section hides an error** — auto-expands and focuses the first invalid field.
- **Shared contact** — Contact section shows the existing locked note; "Add a phone number"
  becomes the contacts-page link.
- **Two reps, same contact** — A adds a phone from lead L1 while B has L2 open: B's panel uses
  B's form values; on save the server re-checks the address. Stage drift banner unchanged.
- **Quick pick goes stale** — a preset is computed on click; if the modal sits open past it, the
  existing min validator / server 5-minute grace refuses on save.
- **Phone width** — sections stack; chips and presets wrap; no horizontal scroll.

## Tests (named before the code)

- **Step 1** — the WhatsApp fill rule: refuses a numbered body slot; refuses `{{lead.owner_name}}`;
  allows `{{contact.full_name}}`, `{{org.name}}`, `{{contact.custom_data.city}}`; refuses when
  Meta's copy has 2 slots and the named body 1; refuses media header, text-header variable,
  dynamic URL / OTP / copy-code buttons, carousel; allows quick-reply / phone / static URL. The
  sync stores Meta's components. `auto_send_blocker` returns `template_needs_values` for an
  imported numbered template. `stage_auto_send` refuses it (422, `reason=template_needs_values`).
  The sweep skips such a row with the new reason text. The WA preview sets `problem`.
  Migration up + down.
- **Step 2** — email fill rule: refuses `{{invoice.number}}`, allows `{{lead.title}}`,
  `{{user.full_name}}`, `{{contact.custom_data.x}}`. `TemplateRead.auto_send_blocker` is set on
  list and single GET; the list issues no extra query per row.
- **Step 3** — `crm-mobile-select` renders `description` and still searches by label; a
  description containing `<img onerror>` renders as text. The picker omits blocked templates,
  shows "1 template hidden …" (none when nothing is hidden, empty state when all are), uses the
  form's live phone. The badge shows the new reason text.
- **Step 4** — sections render Status → Next follow-up → Contact; Assigned to sits in Next
  follow-up; Contact starts collapsed with the summary; an invalid contact field on submit
  expands it; button reads "Save update"; Won/Lost shows the closed note and the payload omits
  the auto-send while the pick returns when the stage goes back to open; the payload for the
  same inputs equals today's.
- **Step 5** — a type chip sets `next_follow_up_type`; each preset sets the expected local time
  and never goes below `min`; "Add a phone number" expands Contact and focuses phone, or shows the
  contacts-page link for a shared contact.

## Steps

| # | Step | Layer | Files (approx.) |
|---|---|---|---|
| 1 | [WhatsApp fill rule + Meta copy](step-1-whatsapp-fill-rule.md) | API | migration, `whatsapp/models.py`, `whatsapp/templates.py`, `whatsapp/meta_variables.py`, `whatsapp/data_access.py`, `conversations/service.py` (fill set), `conversations/template_send_service.py`, `leads/auto_send/service.py`, `sweep_service.py`, tests |
| 2 | [Email fill rule + list flag](step-2-email-rule-and-list-flag.md) | API | `templates/render.py`, `template_send_service.py`, `templates/schemas.py`, `templates/service.py`, `templates/data_access.py`, tests |
| 3 | [Picker: rich rows, hide + note, live contact](step-3-picker.md) | APP | `mobile-select.component.ts`, `follow-up-auto-send-picker.component.ts`, `templates-api.service.ts`, `auto-send-badge.component.ts`, specs |
| 4 | [Form sections](step-4-form-sections.md) | APP | `update-status-modal.component.html/.ts`, spec |
| 5 | [Quick picks + phone jump](step-5-quick-picks.md) | APP | `mobile-datetime.component.ts`, `update-status-modal.component.html/.ts`, picker, specs |

Order: 2 builds on 1's entry point; 3 needs 2's flag; 4 and 5 re-lay the form around the final
picker.
