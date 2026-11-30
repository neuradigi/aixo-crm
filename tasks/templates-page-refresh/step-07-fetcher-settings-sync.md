# Step 7 — Hardened Meta fetcher + Settings sync on the apply function

## Goal

Reading an org's whole template list from Meta is bounded and safe, and Settings → WhatsApp
*Sync templates* uses the shared apply function without deleting local drafts.

## Scope

1. `whatsapp/templates.py` — `fetch_waba_templates(*, waba_id, access_token, api_version, http_client_factory)`
   replaces `_fetch_all_templates`: fields
   `name,language,category,status,components,id,rejected_reason,quality_score`; follows
   `paging.next` only when its host is `graph.facebook.com`; ≤ 50 pages; 60 s overall deadline;
   raises `MetaUnavailable` (HTTP error, bad shape, deadline, foreign host). Fetches all pages
   before returning.
2. `sync_templates` (the full sync) becomes: config → fetch (all pages) → refresh WA row
   content and add rows for Meta-only templates → remove WA rows missing from Meta **only
   when they have a `meta_template_id`** → `apply_meta_snapshot` (status / category /
   quality) → `reconcile_whatsapp_library` (import / link / clear) → commit →
   `finish_snapshot`. SQL through new `whatsapp/data_access` helpers. Returns the Settings
   card's four counts plus `status_changed, quality_changed, imported, cleared`.
3. *(No `mode` flag on `apply_meta_snapshot` — the full sync is its own caller.)*
4. `whatsapp/router.py` Settings sync endpoint: `WhatsAppNotConnected` → 409, `MetaUnavailable`
   → 502, fixed messages.

## Tests

Fetcher refuses a `paging.next` on another host · stops at 50 pages · HTTP 500 →
`MetaUnavailable` · Settings sync keeps a WA row with no Meta id · refreshes a linked row's
external status and quality · still imports a Meta-only template and removes a Meta-deleted one ·
502 vs 409 mapping · existing `TestSync` / `TestLibraryReconcile` pass (updated where they
asserted the old delete-everything rule).
