# Step 1 — WABA ownership at connect + unambiguous routing

## Goal

An org can only connect a WhatsApp Business Account it actually controls, and no template or
phone webhook is ever routed to an org on a disputed WABA claim.

## Scope

1. `whatsapp/schemas.py` — manual-connect request: `waba_id` and `phone_id` match `^\d{1,32}$`;
   `api_version` matches `^v\d+\.\d+$`.
2. `whatsapp/connect.py` manual connect — with the supplied token, call the same Meta reads
   Embedded Signup uses (`MetaGraphClient.get_waba`, `list_phone_numbers`); `phone_id` must be one
   of the WABA's numbers → otherwise 422 `waba_phone_mismatch`. Meta failure → existing connect
   error path.
3. `whatsapp/data_access.py` — `list_live_orgs_for_waba(session, waba_id) -> list[UUID]` (configs
   joined to integrations with `disconnected_at IS NULL`; runs without tenant context, as
   `find_org_by_waba_id` does today).
4. Connect refuses when any **other** org holds the WABA live → 409 `waba_already_connected`
   (same org reconnecting is allowed). Embedded Signup gets the same check.
5. `find_org_by_waba_id` returns `None` when more than one org holds the WABA live and logs the
   WABA id (ids only, no payload).

No migration: the claim spans two tables, so uniqueness is a service check plus the routing
refusal.

## Report must include

SQL to list WABA ids currently held live by more than one org, to run before deploy.

## Tests

Manual connect with a WABA whose numbers don't include `phone_id` → 422 · a WABA another org
holds live → 409 · same org reconnect → OK · `waba_id="12?fields=x#"` → 422 · bad `api_version`
→ 422 · Embedded Signup refuses a WABA another org holds live · `find_org_by_waba_id` with two
live claims → None; with one → that org.
