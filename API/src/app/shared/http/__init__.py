"""HTTP helpers shared across features.

Reusable, security-hardened HTTP surfaces that would otherwise be
re-invented per feature. First entry is
:mod:`shared.http.safe_fetch` — an SSRF-defence fetcher for URL-
based knowledge ingest (``tasks/ai-assistants`` Step 10) that
DNS-resolves every hop and refuses RFC1918 / link-local / loopback
targets. :mod:`shared.http.safe_request` is its counterpart for
outbound requests of any method to user-supplied URLs (chatbot API
Request node, workflow ``call_webhook`` step).
"""
