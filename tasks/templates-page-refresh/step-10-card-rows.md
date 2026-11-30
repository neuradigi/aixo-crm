# Step 10 — Card rows, new columns, row menu, archive confirm

## Goal

Each template appears as a separate rounded row card with AiSensy's columns — Category, one
Status, Type, Health, Created at — on desktop and phone.

## Scope

1. `template-status-badge.component.ts/.html` — new `displayStatus` + `channel` inputs rendering
   coloured uppercase text (README Decision 6; PUBLISHED for non-WhatsApp `approved`); rejected
   keeps the Meta-reason tooltip; existing `internal` / `external` pill mode unchanged.
2. `templates.page.html/.ts`:
   - Columns Name · Channel (`app-channel-chip`) · Category · Status (+ muted "Inactive") · Type
     · Health · Created at · ⋯, with the Category / Type fallbacks from Decision 6.
   - Health: `.status-success` / `-warning` / `-danger` pill (High / Medium / Low) only for
     WhatsApp rows at `approved` / `paused`; else `—`; title "as of <date>".
   - Rows: separate `rounded-xl border border-subtle bg-surface` cards, 8 px gap; bare uppercase
     11 px header; Name and Created at headers sort.
   - Phone: stacked card per row (name + status / channel · category · type · date / health).
   - ⋯ menu: fixed-position (`workflows.page.html:683` pattern) Duplicate · Archive; Archive →
     `ConfirmDialogService.ask({danger: true})`; inline modal removed.
   - `app-empty-state` per tab; "Showing x–y of N" with Previous / Next.
3. Spec additions.

## Tests

Each display status renders its label and colour (email `approved` → PUBLISHED) · rejected shows
the reason tooltip · Health only on approved/paused WhatsApp rows · Category/Type fall back for a
WhatsApp row without extension · clicking Created at switches sort · archive asks through
`ConfirmDialogService` then reloads and clamps the page · empty state text per tab · next page
sends offset 25.
