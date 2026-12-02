# Step 15 — Call webhook: one shape, its own permission, values kept private

## Goal

The webhook step saves what the engine sends: POST, header rows, a body template, success codes and
what to do on failure. Only people with the new `workflows.webhooks` permission can see its URL and
header values, or save a workflow that has one (D5, D15).

## Scope

1. Before this step, the canvas saved settings the engine never read:
   - `body`, while the engine reads `body_template`, so every body went out empty;
   - headers as `"Name: value"` text, which the engine refused as `invalid_headers`;
   - the success codes as comma text;
   - GET / PUT / PATCH, which the engine refused.
2. Engine contract (`CallWebhookConfig`):
   - `url`: https only, up to 2000 characters.
   - `method`: POST only.
   - `body_template`: up to 20,000 characters, may hold `{{variables}}`.
   - `headers`: up to 20 `{name, value}` rows. Each name is an RFC token and can be set only
     once. The routing / framing headers and `Proxy-*` are refused, and a value can't hold a
     line break.
   - `expected_status_codes`: 100–599, defaulting to 200 / 201 / 202 / 204.
   - `on_failure`: `skip` or `error`.
   - At run time the step reads the header rows, and still reads the old `{name: value}`
     map.
3. The `workflows.webhooks` permission:
   - Declared in `workflows/permissions.py` and granted to Admin (and so Owner) in the role
     templates.
   - Migration `0259_bf_workflows_webhooks_perm` adds it and grants it to existing Owner and
     Admin roles.
   - It is the webhook step's `required_permission`, so going live needs it.
   - **Any save touching a webhook step needs it, drafts included**: create, update (the saved
     graph or the replacing one), rollback, import and clone. Someone without it only ever sees
     the step with its values hidden, so a save from them would wipe those values out.
4. Hiding (`hide_webhook_secrets`):
   - It removes the URL and the header values, and keeps the header names and the body.
   - It applies to every response that carries a graph, for callers without the permission:
     the list, get, create, update, status changes, clone, gallery clone, rollback, A/B pair /
     unpair, and version detail.
   - It is always applied to exports and clones.
   - A hidden step still saves as a draft, and can't go live until someone with the
     permission fills it in again.
5. Canvas:
   - New webhook editor:
     - URL;
     - a note that it's sent as POST (an old non-POST step gets a "Send it as POST" fix);
     - the JSON body;
     - header rows with add / remove;
     - success codes;
     - what to do if it fails.
   - Without the permission, the step shows a note and the header names, read-only.
   - Loading a graph moves the old `body`, header text / map and comma codes onto the engine's
     keys, and drops a `POST` method (it's the default).

## Tests

Backend tests are written but **not run yet**. The user will run them in the later full
regression.

- `test_webhook_step.py`:
  - a complete webhook goes live with the default codes;
  - GET, http, forbidden / badly named / repeated headers, the old header map, comma codes,
    out-of-range codes and the old `body` key are refused;
  - a header value with a line break is refused;
  - header rows and the old map are both sent;
  - hiding keeps the names and leaves the saved graph alone, and a hidden step saves only as a
    draft;
  - saving a webhook step needs the permission, and an export carries no URL or header values.
- Frontend: `ng build`, eslint and prettier are clean.
- Manual:
  - As Owner, add Call webhook with a header and turn it on.
  - As an Employee given `workflows.write`, open it: the URL and values are hidden, and
    saving is refused.
