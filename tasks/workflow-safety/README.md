# Workflow safety fixes (live today)

**Goal:** close three problems in the workflow engine that exist **today**, before the larger
workflow-builder rebuild (`tasks/workflow-builder-contract/`, being re-planned) makes more
steps work.

Found by the attacker / absence / architect reviews of the builder plan (2026-12-01) and
verified in code.

---

## The three problems

**1. Outbound calls can reach internal services (SSRF).**
- `flow_control.call_webhook` (`API/src/app/core/workflows/actions/flow_control.py:273-341`)
  POSTs with a raw `httpx.AsyncClient` to any `https://` URL in the node config — no check of
  the resolved address — and stores up to 500 chars of the reply in the step output
  (`response_body`, `response_snippet`), which the workflow's author can read in run history.
  The canvas already saves `url` correctly, so any user who can edit workflows can do this.
- `dict(headers)` runs outside the `try`: a non-dict `headers` errors the whole run;
  `expected_status_codes` saved as a string makes `int in str` raise.
- `send.slack` → `integrations/slack/client.post_message` POSTs to any `https://`
  `webhook_url` with a raw client.
- A hardened client already exists: `core/chatbots/http_client_safe.py` (HTTPS only, DNS gate
  on every resolved address incl. IPv4-mapped IPv6, every redirect hop re-checked, 1 MB cap,
  connect/read timeouts), used by the chatbot API-request node. `shared/http/safe_fetch.py`
  is GET-only.

**2. "Update field" erases a record's other custom fields.**
`records._apply_field_path` (`records.py:150-163`) builds `{"custom_data": {key: value}}` from
an empty payload; `ContactUpdate.custom_data` **replaces** the JSONB
(`contacts/schemas.py:85-86`) and the lead service overwrites it too. Every run on a custom
field wipes the record's other custom values. Reachable today through the API (the canvas
type name is wrong, so not yet from the canvas). The step also accepts any `field_path` the
update schema accepts.

**3. Three built-in workflows install active in every org and don't work.**
`templates_gallery.py` has three `auto_activate=True` system defaults (≈ lines 415, 669, 693):
New Lead Auto-Triage (wrong config keys — most steps skip), Deal Won Alert (Slack, no
webhook), Daily Digest (email, no template; triggers on every `lead.updated`). Seeds are
written straight to the DB, bypassing `validate_graph`.

---

## Decisions

**D1. One hardened client for outbound calls, in `shared/`.** Move
`core/chatbots/http_client_safe.py` → `shared/http/safe_request.py` (its two users — the chatbot
API-request node and its test — import from there) and harden it before sharing (reviews,
2026-12-01):
- **Allowlist, not denylist:** an address must be globally routable (`ip.is_global`), and IPv4
  hidden in IPv6 (mapped, NAT64, 6to4, Teredo) is unwrapped and checked — closes CGNAT
  (`100.64/10`, Alibaba metadata), documentation ranges, NAT64 tricks. `safe_fetch.py` uses the
  same `is_disallowed_ip`, so the two clients can't disagree.
- **Connect to the vetted address** (rewritten URL + original `Host` + TLS SNI, certificate
  still verified for the hostname) — closes DNS rebinding. Verified live against example.com.
- **Body streamed and capped** (it used to read the whole reply, then slice); `0` = don't read.
- **Overall deadline per hop**; relative redirects resolved against the hostname;
  `follow_redirects=False` option; raw `content` body alongside `json_body` (not both).

**D2. `call_webhook` hardening:**
- Unsafe URL (private / loopback / link-local / reserved address, bad scheme, unresolvable,
  unsafe redirect) → skip `validation_failed`, reason `unsafe_webhook_url`; no network I/O.
- `headers` must be a dict of strings; names `Host`, `Content-Length`, `Transfer-Encoding`,
  `Connection` and `Proxy-*` are refused, and CR/LF in any name or value is refused → skip
  `invalid_headers` (instead of erroring the run).
- `expected_status_codes` must be a list of ints, else the default list is used.
- The step output keeps only `webhook_status`; reply text is never stored.
- POST only (unchanged); redirects are not followed (a 3xx is recorded as the status, so the
  body and headers are never re-sent to another origin) and the reply body is not read.
- Errors carry stable reason codes only — never reply text, resolver detail or the internal
  address (`request_error` keeps just the exception type).
- The URL and headers are static config (never template-rendered), so record data can't steer
  them.

**D3. Slack only to Slack (stop-gap).** `post_message` accepts only `https://hooks.slack.com/...`
(host exact match on the parsed URL; `user@` tricks and look-alike hosts fail). Anything else →
`SlackError` → the step skips as today. Target shape, recorded for the builder rebuild: an
org-level Slack connection (secret stored encrypted, node picks a channel) — HubSpot, Pipedrive
and Zoho all work that way (unsourced); a raw webhook URL per node is a bearer secret copied
into every workflow version and export.

**D4. "Update field" merges and is limited (as built, step 2).**
- **Merge in the owning service, row-locked:** `contacts.service.update_contact(merge_custom_data=True)`
  and `leads.service.update_lead(merge_into_org=…)` load the record locked (`FOR UPDATE`, scoped to
  the run's org) and merge the validated keys into the stored `custom_data`, so other keys survive
  and two concurrent merges can't drop each other's key. Validation, audit and `*.updated` events
  are unchanged. The edit form keeps replace semantics.
- **Writable paths:** `custom_data.<key>` (the service rejects a key the org hasn't defined) or a
  plain field of the entity's update schema; references (`*_id`), the whole `custom_data` object,
  nested or empty keys and unknown paths → skip `field_not_editable` (no more silent drops).
- **Update stage** goes through `leads.service.move_stage_for_lead` (status kept in sync, won/lost
  stamped, `lead.status_changed`); a Lost stage needs `lost_reason`.
- **Not done here (deliberately):** moving the chatbot save-target rules to a shared home — it
  touches ~8 chatbot files; done with the builder rebuild, where the canvas field picker needs
  one shared list anyway.

**D5. Built-in workflows install as ordinary drafts for new orgs (as built, step 3).** The
gallery's `auto_activate` / `is_system_default` switches are removed (nothing used them after
this change); the seeder always installs `draft`, `is_system_default=False`, so the three can be
archived like any workflow. Their descriptions no longer say "install active"; Daily Digest says
to pick a template and schedule first. Rows installed earlier keep their flag and archive lock.
Existing orgs are untouched — the report gives SQL to list them and pause the never-edited
(`current_version = 1`) active copies. Fixing their graphs belongs to the builder rebuild.

Benchmark (unsourced): HubSpot's webhook action uses account-level secrets, signs requests and
retries; Zoho webhooks are reusable org-level actions with connection-based auth. Ours stays
POST-only with inline static headers, no signing, no retries — a deliberate stop-gap; signing,
a secret store and org-level Slack are for the builder rebuild.

### Revisions for steps 2–3 (from the reviews — to confirm with the user before those steps)
- Step 2 should reuse the chatbot save-target rules (`core/chatbots/save_target_registry.py`:
  writable standard fields, defined-custom-key check, system-column blocklist), moved to a
  neutral core home, and merge custom fields **atomically in the owning service**
  (`custom_data || patch`) instead of read-then-write in the workflow step. Also fix
  `record.update_lead_stage`, which silently drops the stage (`LeadUpdate` excludes it) —
  route it through `leads.service.move_stage_for_lead`.
- Step 3: drafts alone leave workflows that can't be activated (missing templates) or archived
  (`is_system_default`); set `is_system_default=False` and fix their descriptions; consider an
  Alembic data migration pausing untouched (`current_version = 1`) copies in existing orgs.

---

## Cases

- **Webhook to `https://10.0.0.5/admin`, `https://127.0.0.1`, `https://[::1]`, `https://[::ffff:127.0.0.1]`** → skipped, no request sent.
- **Public URL that redirects to a private address** → refused at the redirect hop.
- **Hostname resolving to a private address** → refused before connecting.
- **Webhook headers saved as text** (current canvas) → skipped `invalid_headers`, run continues.
- **Slack URL not on hooks.slack.com** → skipped.
- **Two workflows update different custom fields of the same contact at the same time** → the merge reads then writes; the later write can drop the earlier key (row-level race). Accepted for now; noted for the builder rebuild (atomic JSONB merge).
- **What is asserted by the caller?** The URL / headers / field path in node config are user input; all are checked at run time here. Save-time validation comes with the builder rebuild.

---

## Tests (named before the code)

**Step 1**
- `call_webhook` to `https://127.0.0.1/x`, a host resolving to 10.x, and a public host whose 302 points to `https://169.254.169.254/` → skipped `unsafe_webhook_url`; no request reaches the private target.
- Text `headers`, a `Host` header, and a header value containing `\r\n` → skipped `invalid_headers`.
- `expected_status_codes: "200,201"` → default list used, no exception.
- A successful call's output contains `webhook_status` and no response text.
- `post_message` to `https://example.com/hook` → `SlackError`; to `https://hooks.slack.com/services/...` → sent (mocked transport).
- Existing chatbot API-request tests pass against the moved client.

**Step 2** — updating `custom_data.b` keeps `custom_data.a`; `field_path: "org_id"` → skipped.

**Step 3** — a new org gets the three system defaults as drafts; existing orgs unchanged.

---

## Steps

| # | Step | Files |
|---|---|---|
| 1 | Hardened outbound calls: move + harden the safe client in `shared/http/`; `call_webhook` through it; Slack host lock; one IP rule for `safe_fetch` too | `shared/http/safe_request.py` (moved), `shared/http/safe_fetch.py`, `chatbots/nodes/api_request.py`, `workflows/actions/flow_control.py`, `integrations/slack/client.py`, tests |
| 2 | Update field: merge custom fields; editable-field allowlist | `workflows/actions/records.py`, tests |
| 3 | Built-in workflows install as drafts; SQL for existing copies | `workflows/templates_gallery.py`, tests |
