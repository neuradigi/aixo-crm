# Step 9 — Page top: header, search, Sync Status, status tabs, channel chips

## Goal

The top of the templates page looks and works like AiSensy's: search + Sync Status, status tabs
with icons, channel chips with counts — and the selection survives links and Back.

## Scope

1. `templates-api.service.ts` — `TemplateDisplayStatus` type; `list()` sends `display_status[]`;
   `counts()` takes `{display_status, q}`; `syncAll()` → `POST /templates/sync-external`.
2. `templates.page.html/.ts`:
   - `app-page-header` "Templates" with **New template** (`btn btn-primary`, `templates.write`).
   - Toolbar: `.input` search with leading `search` icon (contacts pattern) · **Sync Status**
     `btn btn-secondary` with `refresh-cw` spinning while running (staff pattern), shown with
     `templates.submit_external` and an unfiltered WhatsApp count ≥ 1; success toast with counts,
     429 → "Synced moments ago — try again in N s", 409/502 → message; reloads list + counts.
   - Tabs per README Decision 3 (tablist roles, roving tabindex, arrow keys; `staff.page.html:108`).
   - Chip row per Decision 5 (`.chip` / `.chip-active` + mono count).
   - Removed: channel tabs, Meta-status / active / sort selects, "Show archived", Clear filters.
   - `UrlFilterStateDirective` holds tab, chip, search, sort, page.
   - Counts request cancels the previous one; the 15 s poll refreshes list **and** counts;
     `pageIndex` clamps when the total shrinks.
3. `templates.page.spec.ts` rewritten (the current one is stale).

The table body stays as today (column filters removed from its header) until Step 10.

## Tests

Clicking Draft sends `display_status=[draft, not_submitted]` · a chip sends one channel and shows
its count · search debounces and refreshes counts · a slower earlier counts response is dropped ·
URL `?tab=rejected&channel=whatsapp` opens that view · Sync calls the endpoint, spins, toasts,
reloads · 429 shows the seconds · Sync hidden without permission or WhatsApp templates · arrow
keys move between tabs.
