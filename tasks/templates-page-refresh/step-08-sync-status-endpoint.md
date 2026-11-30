# Step 8 — Sync Status endpoint + hourly refresh

## Goal

The templates page can run the full Meta sync for its org safely, and Health / status stay
current even when no one clicks and no webhook arrives.

## Scope

1. `shared/rate_limit_shared.py` — `release_cooldown(key)` (DEL) and
   `cooldown_remaining_seconds(key)` (PTTL), with the same in-process fallback.
2. `templates/service.py` — `sync_org_with_meta(session, org_id, actor_id)`: lock
   `templates:sync-run:{org_id}` (120 s, released in `finally`); refuse if
   `templates:sync:{org_id}` cooldown is active; config → `fetch_waba_templates` →
   `apply_meta_snapshot(mode="full")` → commit → `finish_snapshot`; set the 30 s cooldown only
   after success.
3. `templates/router.py` — `POST /templates/sync-external` (declared before `/{template_id}`
   routes), `templates.submit_external`. Returns `{checked, status_changed, quality_changed,
   imported, cleared}`; 429 `{retry_after_seconds}`; 409 `whatsapp_not_connected`; 502 fixed
   message.
4. `templates/tasks.py` + `celery_config.py` — hourly beat `templates-meta-refresh`: for every org
   with a connected WhatsApp integration and token, set context → fetch →
   `apply_meta_snapshot(mode="status")`; one org's failure is logged and does not stop the rest.

## Tests

Employee → 403 · second call while the lock is held → 429 with seconds · call within 30 s of a
success → 429 · a failed run leaves no cooldown · full run imports, clears and updates status +
quality and returns the counts · no WhatsApp config → 409 · Meta error → 502 · hourly task visits
only connected orgs and continues after one fails.
