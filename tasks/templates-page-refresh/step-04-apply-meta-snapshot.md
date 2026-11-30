# Step 4 — One function applies Meta's template data; status webhook uses it

## Goal

There is one place that turns Meta's view of templates into our rows (status, reason, category,
quality), and the status webhook already goes through it.

## Scope

1. `whatsapp/constants.py` — one Meta-status map → `(submission_status, external_status)`
   replacing `_META_EVENT_TO_STATUS` and `_WA_STATUS_TO_CENTRAL_EXTERNAL`
   (`sync.py`'s `META_STATUS_TO_EXTERNAL` moves in Step 5).
2. `whatsapp/data_access.py` — `list_templates_for_update(session, org_id, meta_template_ids,
   name_language_keys, integration_id=None)`; `templates/data_access.py` —
   `list_linked_for_update(session, org_id, template_ids, external_provider_ids)`. One read
   each per batch, explicit `org_id`, `FOR UPDATE` in id order: concurrent writers take turns
   on a row, so the in-memory freshness check (`last_synced_at` / `quality_updated_at`) sees
   the other writer's committed values — the compare-and-set — and the ORM flush keeps the
   writes batched. *(Implemented this way instead of per-row `UPDATE … WHERE` helpers, which
   would cost one query per template.)*
3. `whatsapp/template_sync_service.py` — `apply_meta_snapshot(session, *, org_id, integration,
   items, mode, actor_id, observed_at) -> SnapshotResult`: batched reads → pure diff → DAL
   writes; quality from `quality_score.score` / `.date` (or webhook value + `entry.time`), stored
   only if one of the four values and newer than `quality_updated_at`; central `category`
   derived via `_META_CATEGORY_TO_LIBRARY`; archived central rows get WA data only; a linked
   central row at `n_a` stays `n_a`; no review rows. Does **not** commit.
   `finish_snapshot(result, actor_id)` — call after commit: per-template rejected/paused alert, or
   one digest when > 1 template moved; one audit event with actor and counts.
4. `whatsapp/templates_service.py` `apply_template_status_update` becomes a thin caller:
   build one item → `apply_meta_snapshot(mode="status")` → commit → `finish_snapshot`. Its own
   lookups, map and inline notify go.

`mode="full"` (import / link / clear) is wired in Step 7.

## Tests

APPROVED→REJECTED sets submission_status, external_status and reason, one alert, no review row ·
quality object stored with its date · an older quality ignored · `"PURPLE"` not stored · archived
row → no status change, no alert · `n_a` linked row stays `n_a` · an observation older than
`last_synced_at` changes nothing · Meta MARKETING on a UTILITY template updates both categories ·
three moved templates → one digest · query count is the same for 1 and 50 items · existing
status-webhook tests pass.
