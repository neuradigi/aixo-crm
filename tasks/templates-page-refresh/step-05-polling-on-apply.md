# Step 5 — Per-template sync and the 2-min sweep use the apply function

## Goal

Manual per-template sync and background polling write exactly what the webhook writes, stop
flooding the review trail, and fail with a clear error instead of a 500.

## Scope

1. `templates/sync.py` `sync_external_status` — single-template GET with fields
   `status,rejected_reason,category,language,name,quality_score` → one item →
   `apply_meta_snapshot(mode="status")` → commit → `finish_snapshot`. Its review-row write,
   `META_STATUS_TO_EXTERNAL` map and direct WA-row writes go. `MetaGraphError` →
   `MetaUnavailable`.
2. `sync_all_pending` (used by the 2-min Celery task) keeps its pending/paused selection and goes
   through the same call.
3. `templates/router.py` `POST /{id}/sync-external` — 10 s cooldown per template
   (`acquire_cooldown`), 429 body `{retry_after_seconds}`; `MetaUnavailable` → 502 with a fixed
   message (Meta's text logged).

## Tests

Per-template sync writes no review row and updates `submission_status` · second call within 10 s
→ 429 · Meta HTTP error → 502 with the fixed message · sweep still selects pending/paused only and
applies quality · `tests/templates/test_status_sync.py` updated for "no review row".
