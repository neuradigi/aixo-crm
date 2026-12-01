# Step 1 — Safe outbound calls

## Goal

No workflow or chatbot step can make the server call an internal address, and run history
never holds a third party's reply.

## Scope

1. `git mv core/chatbots/http_client_safe.py shared/http/safe_request.py`; harden per README D1
   (allowlist incl. embedded IPv4, connect to vetted IP with Host + SNI, streamed body cap,
   per-hop deadline, `follow_redirects` option, relative redirects, `content` body).
2. `shared/http/safe_fetch.py` uses `is_disallowed_ip`.
3. `workflows/actions/flow_control.py` `call_webhook`: through `safe_request`, no redirects, body
   not read, header rules, status-list fallback, stable reason codes only.
4. `integrations/slack/client.py`: host must be `hooks.slack.com`.
5. `chatbots/nodes/api_request.py` + its test import the moved module.

## Tests

`tests/shared/test_safe_request.py` (vetted-IP + Host + SNI, redirect to private refused,
relative redirect, no-follow returns 3xx, body cap / skip, json+content exclusive) ·
`tests/workflows/test_flow_control.py` (private literals incl. IPv6 / mapped, host resolving
private, redirect not followed, unsafe headers, empty headers send, bad status list, output has
no reply text) · `tests/test_slack_client_host.py` (look-alike hosts refused, Slack host posts) ·
chatbot IP tests extended (CGNAT, documentation, NAT64, 6to4).
