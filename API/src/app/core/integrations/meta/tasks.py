"""Celery task: fetch + ingest a Meta Lead Ads lead.

Meta's `leadgen` webhook payload carries only the lead's `leadgen_id`
— not the field values. The worker has to call
`GET https://graph.facebook.com/v19.0/{leadgen_id}?fields=field_data,...`
with the matching Page-scoped token to get the actual answers the
visitor submitted, then translate them through the subscription's
field mapping into a `ContactCreate` + `LeadCreate`.

Lifecycle:

  1. Look up the (org_id, integration_id, page_token) tuple by
     `page_id` from the cached `meta_page_tokens` table (populated
     during `subscribe_page`). Missing → DLQ + abort. (Webhook
     receiver has already authenticated the delivery via HMAC; the
     only reason a `page_id` would be unknown here is a race between
     a Page being subscribed-then-unsubscribed and Meta's still-in-
     flight delivery, which is rare but worth surfacing in DLQ.)
  2. Push the org's tenant context so RLS authorises every
     subsequent read/write.
  3. Find the `integration_subscriptions` row by `external_form_id`.
     None or disabled → DLQ.
  4. Idempotency: skip if `(org_id, attribution.external_lead_id)`
     already exists. The partial UNIQUE index from migration 0049
     enforces this at the DB level too.
  5. Fetch `/{leadgen_id}` with the Page token, asking for the ad /
     ad set / campaign ids and names. Meta only returns ad fields to
     tokens with ad-account permissions, so a permission error retries
     once with the answers alone.
  6. `lead_intake.ingest_mapped_lead` maps `field_data` through the
     subscription's field mapping, finds or creates the contact and
     creates the lead with `source=meta_ads` + attribution
     `{external_form_id, external_lead_id, page_id, ad_id, ad_name,
     adset_id, adset_name, campaign_id, campaign_name, is_organic}`.
     Any failure there lands in the DLQ.
  7. Emit `integration.webhook.received` audit.

Retry policy: same as the Google task — autoretry on
`(ConnectionError, TimeoutError)` only; structural errors DLQ
immediately. Exponential backoff capped at 1 hour, 5 retries.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import httpx
from sqlalchemy import text

try:
    from celery import shared_task as _shared_task

    HAS_CELERY = True
except ImportError:  # pragma: no cover - celery absent in dev
    HAS_CELERY = False

    def _shared_task(*decorator_args: Any, **decorator_kwargs: Any):
        def _wrap(fn):
            class _Stub:
                __name__ = fn.__name__
                __doc__ = fn.__doc__

                def __call__(self, *a, **kw):
                    return fn(*a, **kw)

                def delay(self, *a, **kw):
                    return None

                def apply(self, args=None, kwargs=None, **_):
                    return fn(*(args or ()), **(kwargs or {}))

            return _Stub()

        if decorator_args and callable(decorator_args[0]) and not decorator_kwargs:
            return _wrap(decorator_args[0])
        return _wrap


from datetime import UTC

from config import META_GRAPH_API_VERSION
from src.app.core import audit
from src.app.core.integrations.crypto import decrypt
from src.app.core.integrations.dlq import record_dlq as _record_dlq
from src.app.core.integrations.lead_intake import describe_error, ingest_mapped_lead
from src.app.core.integrations import data_access as integrations_da
from src.app.core.integrations.models import IntegrationProvider, IntegrationStatus
from src.app.core.integrations.service import find_subscription
from src.app.core.leads.models import LeadSource
from src.app.shared.context import RequestContext, reset_context, set_context
from src.app.shared.db import async_session

logger = logging.getLogger(__name__)


_GRAPH_BASE = "https://graph.facebook.com"
_HTTP_TIMEOUT = 15.0

# Ad attribution fields on the Lead object. Meta returns them only to
# tokens with ad-account permissions; without them the request fails,
# so `_fetch_leadgen_details` retries with `_LEAD_FIELDS_BASE`.
_AD_ATTRIBUTION_KEYS = (
    "ad_id",
    "ad_name",
    "adset_id",
    "adset_name",
    "campaign_id",
    "campaign_name",
    "is_organic",
)
_LEAD_FIELDS_BASE = "id,created_time,field_data"
_LEAD_FIELDS_FULL = ",".join((_LEAD_FIELDS_BASE, "form_id", *_AD_ATTRIBUTION_KEYS))
# Graph error codes for a missing permission (10, 200) or a field the
# token may not read (100).
_RETRY_WITHOUT_AD_FIELDS_CODES = frozenset({10, 100, 200})


# --- Celery entrypoint ---------------------------------------------------


@_shared_task(
    name="src.app.core.integrations.meta.tasks.process_meta_lead",
    autoretry_for=(ConnectionError, TimeoutError),
    max_retries=5,
    retry_backoff=5,
    retry_backoff_max=3600,
    retry_jitter=True,
)
def process_meta_lead(payload: dict[str, Any]) -> dict[str, Any]:
    """Sync entrypoint — bridges into async via `asyncio.run`.

    `payload` is the slice the webhook receiver extracted from the
    `entry.changes.value` envelope, with at minimum `leadgen_id`,
    `form_id`, `page_id`. May also carry `ad_id`, `campaign_id`,
    `created_time`.

    A transport error (``ConnectionError`` / ``TimeoutError``) is left
    to ``autoretry_for`` — exponential backoff from ~5 seconds — so a
    first fetch Meta didn't answer is retried within seconds, not after
    Celery's 3-minute default delay.
    """
    return asyncio.run(process_meta_lead_async(payload=payload))


# --- Async body ----------------------------------------------------------


async def process_meta_lead_async(
    *,
    payload: dict[str, Any],
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Resolve page → integration → subscription, fetch leadgen
    details, create the lead.

    `http_client` is injectable for tests — production opens a fresh
    httpx client per call.

    Outcomes (mirror the Google task for UI consistency):
      `{"status": "created", "lead_id": ...}`,
      `{"status": "duplicate", "lead_id": ...}` (replay of an already-
      processed leadgen_id), or `{"status": "dlq", "reason": ...}`.
    """
    page_id = _extract_page_id(payload)
    leadgen_id = _extract_leadgen_id(payload)
    form_id = _extract_form_id(payload)

    if not page_id or not leadgen_id:
        # Webhook receiver normally guards against this; a malformed
        # entry slipping through is filed with the org its form belongs to.
        return await _file_unfetchable(
            payload,
            form_id=form_id,
            reason="missing_ids",
            error=(
                f"payload missing page_id or leadgen_id "
                f"(page_id={page_id!r}, leadgen_id={leadgen_id!r})"
            ),
        )

    # 1. Resolve page_id → (org_id, integration_id, page_token) via
    # the unscoped cache lookup. The webhook delivery has no JWT, no
    # tenant context — `page_id` is what tells us which tenant.
    async with async_session() as session:
        mapping = await _load_page_token_unscoped(session, page_id)
    if mapping is None:
        return await _file_unfetchable(
            payload,
            form_id=form_id,
            reason="no_page_token",
            error=(
                f"No saved token for Facebook Page {page_id} — subscribe the Page again "
                "in Integrations → Meta Ads, then retry."
            ),
        )

    org_id, integration_id, page_token, integration_status = mapping
    if integration_status == IntegrationStatus.disconnected:
        return _skip_disconnected(org_id=org_id, leadgen_id=leadgen_id)

    ctx_token = set_context(RequestContext(org_id=org_id, user_id=None))
    try:
        async with async_session() as session:
            if not form_id:
                await _record_dlq(
                    session,
                    provider=IntegrationProvider.meta_ads,
                    org_id=org_id,
                    integration_id=integration_id,
                    payload=payload,
                    error_message="payload missing form_id",
                )
                return {"status": "dlq", "reason": "missing_form_id"}

            subscription = await find_subscription(
                session,
                integration_id=integration_id,
                external_form_id=form_id,
            )
            if subscription is None or not subscription.enabled:
                await _record_dlq(
                    session,
                    provider=IntegrationProvider.meta_ads,
                    org_id=org_id,
                    integration_id=integration_id,
                    payload=payload,
                    error_message=(f"no enabled subscription for form {form_id}"),
                )
                return {"status": "dlq", "reason": "no_subscription"}

            # Idempotency — skip if we've already processed this
            # leadgen_id for this org. Belt-and-suspenders the UNIQUE
            # index from migration 0049.
            existing = await _find_lead_by_external_id(
                session, org_id=org_id, external_lead_id=leadgen_id
            )
            if existing is not None:
                return {"status": "duplicate", "lead_id": str(existing)}

            # 2. Fetch the leadgen details from Meta's Graph API.
            details = await _fetch_leadgen_details(
                leadgen_id=leadgen_id,
                page_token=page_token,
                http_client=http_client,
            )
            if details is None:
                # Treat fetch failures as DLQ-able — Meta either
                # 404'd (lead deleted), 401'd (page token revoked),
                # or 5xx'd (transient — celery's retry would have
                # caught it already; if we're here it persisted).
                await _record_dlq(
                    session,
                    provider=IntegrationProvider.meta_ads,
                    org_id=org_id,
                    integration_id=integration_id,
                    payload=payload,
                    error_message=(f"failed to fetch leadgen {leadgen_id} from Meta"),
                )
                return {"status": "dlq", "reason": "fetch_failed"}

            # 3. Map the answers and create contact + lead. Anything that
            # still fails (a custom value of the wrong type, a DB error)
            # goes to the DLQ for replay rather than being dropped.
            try:
                result = await ingest_mapped_lead(
                    session,
                    org_id=org_id,
                    subscription=subscription,
                    answers=_answers_from_field_data(details),
                    source=LeadSource.meta_ads,
                    attribution=_build_attribution(payload, leadgen_id, details),
                    fallback_label="Meta Ads lead",
                )
            except (ConnectionError, TimeoutError):
                raise
            except Exception as exc:
                logger.exception("process_meta_lead: lead create failed for leadgen %s", leadgen_id)
                async with async_session() as dlq_session:
                    await _record_dlq(
                        dlq_session,
                        provider=IntegrationProvider.meta_ads,
                        org_id=org_id,
                        integration_id=integration_id,
                        payload=payload,
                        error_message=f"lead create failed: {describe_error(exc)}",
                    )
                return {"status": "dlq", "reason": "create_failed"}

        await audit.log(
            "integration.webhook.received",
            entity_type="lead",
            entity_id=result.lead_id,
            after={
                "provider": "meta_ads",
                "integration_id": str(integration_id),
                "external_form_id": form_id,
                "external_lead_id": leadgen_id,
                "ingest_action": result.action,
                "page_id": page_id,
                "lead_id": str(result.lead_id),
                "contact_id": str(result.contact_id),
            },
        )
        return {"status": "created", "lead_id": str(result.lead_id)}
    finally:
        reset_context(ctx_token)


# --- payload extractors --------------------------------------------------


def _extract_page_id(payload: dict[str, Any]) -> str | None:
    v = payload.get("page_id")
    return str(v) if v is not None else None


def _extract_leadgen_id(payload: dict[str, Any]) -> str | None:
    v = payload.get("leadgen_id")
    return str(v) if v is not None else None


def _extract_form_id(payload: dict[str, Any]) -> str | None:
    v = payload.get("form_id")
    return str(v) if v is not None else None


async def _file_unfetchable(
    payload: dict[str, Any], *, form_id: str | None, reason: str, error: str
) -> dict[str, Any]:
    """A delivery the worker can't fetch (no ids, or no saved token for
    its Page). The lead form's subscription tells which org it is for:
    a connected integration gets it in its Failed deliveries (retryable
    once the Page is subscribed again); a disconnected one is skipped.
    A form no org attached — e.g. Meta's webhook "Test" sample — has no
    Failed deliveries to land in, so it is logged and audited instead."""
    async with async_session() as session:
        route = (
            await integrations_da.find_meta_form_route_unscoped(session, form_id=form_id)
            if form_id
            else None
        )
        if route is None:
            logger.warning(
                "process_meta_lead: unrouted delivery form=%s page=%s (%s)",
                form_id,
                payload.get("page_id"),
                error,
            )
            await audit.log(
                "integration.webhook.unrouted",
                entity_type="webhook_attempt",
                after={
                    "provider": "meta_ads",
                    "form_id": form_id,
                    "page_id": payload.get("page_id"),
                    "leadgen_id": payload.get("leadgen_id"),
                    "reason": error[:500],
                },
                org_id=None,
            )
            return {"status": "unrouted", "reason": reason}
        org_id, integration_id, integration_status = route
        if integration_status == IntegrationStatus.disconnected:
            return _skip_disconnected(org_id=org_id, leadgen_id=payload.get("leadgen_id"))
        ctx_token = set_context(RequestContext(org_id=org_id, user_id=None))
        try:
            await _record_dlq(
                session,
                provider=IntegrationProvider.meta_ads,
                org_id=org_id,
                integration_id=integration_id,
                payload=payload,
                error_message=error,
            )
        finally:
            reset_context(ctx_token)
    return {"status": "dlq", "reason": reason}


def _skip_disconnected(*, org_id: uuid.UUID, leadgen_id: Any) -> dict[str, Any]:
    """The org disconnected Meta Ads: a delivery still in flight (or a
    Page Meta hasn't stopped yet) creates no lead and reads nothing."""
    logger.info(
        "process_meta_lead: skipped leadgen %s — Meta Ads is disconnected for org %s",
        leadgen_id,
        org_id,
    )
    return {"status": "skipped", "reason": "integration_disconnected"}


def _answers_from_field_data(details: dict[str, Any]) -> dict[str, list[str]]:
    """Flatten Meta's `field_data: [{name, values:[v]}, ...]` into
    `{question_key: [values]}` — a checkbox question can carry several."""
    answers: dict[str, list[str]] = {}
    for entry in details.get("field_data") or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        values = entry.get("values")
        if not name or not isinstance(values, list):
            continue
        # Meta's Lead Ads Testing Tool returns synthetic submissions whose
        # field values are literally "<test lead: dummy data for {name}>" —
        # not real user input. Skip them so the lead falls back to the
        # phone / email / "Meta Ads lead" label.
        kept = [
            v
            for v in values
            if isinstance(v, str) and v and not v.startswith("<test lead: dummy data")
        ]
        if kept:
            answers[str(name)] = kept
    return answers


def _build_attribution(
    payload: dict[str, Any], leadgen_id: str, details: dict[str, Any]
) -> dict[str, Any]:
    """`{external_form_id, external_lead_id, page_id}` plus whichever ad
    fields are known. Graph values win; the webhook's `ad_id` /
    `adset_id` (Meta's `adgroup_id`) fill in when Graph withheld them."""
    attr: dict[str, Any] = {
        "external_form_id": payload.get("form_id"),
        "external_lead_id": leadgen_id,
        "page_id": payload.get("page_id"),
    }
    for key in _AD_ATTRIBUTION_KEYS:
        value = details.get(key)
        if value is None or value == "":
            value = payload.get(key)
        if value is not None and value != "":
            attr[key] = value
    return attr


# --- internals -----------------------------------------------------------


async def _load_page_token_unscoped(
    session, page_id: str
) -> tuple[uuid.UUID, uuid.UUID, str, IntegrationStatus] | None:
    """Resolve `page_id → (org_id, integration_id, page_token,
    integration status)` by raw SQL (bypasses the tenant filter — the
    receiver has no tenant context yet). The webhook HMAC has already
    authenticated the delivery; this lookup tells us which tenant to
    push onto the request context, and whether it is still connected.

    Returns None if no row caches a token for this page_id (Page was
    unsubscribed in the time between Meta queuing the delivery and
    our worker picking it up; rare but worth DLQ-ing for visibility).
    """
    sql = text(
        """
        SELECT pt.org_id, pt.integration_id, pt.page_token_enc, i.status
        FROM tbl_meta_page_tokens pt
        JOIN tbl_integrations i ON i.id = pt.integration_id
        WHERE pt.page_id = :page_id
        LIMIT 1
        """
    )
    row = (await session.execute(sql, {"page_id": page_id})).mappings().first()
    if row is None:
        return None
    return (
        row["org_id"],
        row["integration_id"],
        decrypt(row["page_token_enc"]),
        IntegrationStatus(row["status"]),
    )


async def _find_lead_by_external_id(
    session, *, org_id: uuid.UUID, external_lead_id: str
) -> uuid.UUID | None:
    """Idempotency lookup — does this org already have a lead whose
    `attribution->>'external_lead_id'` matches? Uses the partial
    UNIQUE index from 0049."""
    sql = text(
        """
        SELECT id FROM tbl_leads
        WHERE org_id = :org_id
          AND attribution->>'external_lead_id' = :ext_id
        LIMIT 1
        """
    )
    return (
        await session.execute(sql, {"org_id": str(org_id), "ext_id": external_lead_id})
    ).scalar()


async def _fetch_leadgen_details(
    *,
    leadgen_id: str,
    page_token: str,
    http_client: httpx.AsyncClient | None,
) -> dict[str, Any] | None:
    """GET `/{leadgen_id}` with the answers plus the ad attribution
    fields; on a permission error, once more with the answers alone.
    Returns the response body on success, None on any other error —
    caller routes to DLQ on None.

    Transport errors re-raise as ConnectionError so Celery's autoretry
    fires. A 4xx/5xx response means the lead is unfetchable; DLQ is
    the right home."""
    url = f"{_GRAPH_BASE}/{META_GRAPH_API_VERSION}/{leadgen_id}"
    response = await _graph_get(url, _LEAD_FIELDS_FULL, page_token, http_client)
    if response.status_code != 200 and (
        _graph_error_code(response) in _RETRY_WITHOUT_AD_FIELDS_CODES
    ):
        logger.info("process_meta_lead: leadgen %s retried without ad fields", leadgen_id)
        response = await _graph_get(url, _LEAD_FIELDS_BASE, page_token, http_client)

    if response.status_code != 200:
        logger.warning(
            "process_meta_lead: leadgen %s returned status=%s",
            leadgen_id,
            response.status_code,
        )
        return None
    try:
        return response.json()
    except ValueError:
        return None


async def _graph_get(
    url: str, fields: str, page_token: str, http_client: httpx.AsyncClient | None
) -> httpx.Response:
    params = {"fields": fields, "access_token": page_token}
    try:
        if http_client is not None:
            return await http_client.get(url, params=params)
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            return await client.get(url, params=params)
    except (httpx.HTTPError, httpx.TimeoutException) as exc:
        # %r — a timeout's message is empty; the class name says what failed.
        logger.warning("process_meta_lead: leadgen fetch failed (%r)", exc)
        # Re-raise as ConnectionError so the Celery autoretry kicks in.
        raise ConnectionError(str(exc)) from exc


def _graph_error_code(response: httpx.Response) -> int | None:
    """`error.code` from a Graph error body, or None when absent."""
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, int) else None


# --- Step 4 (whatsapp-platform-upgrade): Meta data-deletion worker -------


@_shared_task(
    name="src.app.core.integrations.meta.tasks.delete_meta_user_data",
    autoretry_for=(ConnectionError, TimeoutError),
    max_retries=3,
    retry_backoff=10,
    retry_backoff_max=600,
    retry_jitter=True,
)
def delete_meta_user_data(request_id: str) -> dict[str, Any]:
    """Sync Celery entrypoint — bridges into async via ``asyncio.run``.

    ``request_id`` is the ``tbl_meta_data_deletion_requests.id`` row the
    callback just inserted. Worker re-reads the row to discover which
    orgs to scrub; it does NOT trust task-arg state beyond the id."""
    return asyncio.run(delete_meta_user_data_async(request_id=request_id))


# Expose under the .delay() name the caller in `data_deletion.py` uses.
delete_meta_user_data_async_task = delete_meta_user_data


async def delete_meta_user_data_async(
    *,
    request_id: str,
) -> dict[str, Any]:
    """Anonymise every WhatsApp-sourced conversation + message owned by
    the orgs Meta's deletion callback flagged.

    Scope (kept narrow to satisfy Meta App Review without dragging
    GDPR-class compliance work into this step):

      * For each affected org, find conversations on ``channel=whatsapp``
        and wipe ``messages.text`` / ``payload`` / ``attachments``.
        Conversation `external_id` is replaced with a sentinel so the
        natural-key index can't accidentally re-attach future webhooks
        to a deleted thread.
      * Skip contact-record anonymisation — that's Phase-8 compliance
        work. WhatsApp message content is the actual PII Meta cares
        about for this callback.
      * The integration row's ``meta_user_id`` is nulled so a
        subsequent reconnect mints a fresh identity and won't fall
        into this same deletion result accidentally.

    Status transitions: pending → in_progress → completed/failed. Audit
    log fires once per affected org (``compliance.meta_data_deletion.
    executed``) plus one terminal event."""
    from sqlalchemy import select

    from src.app.core.integrations.meta.models import (
        MetaDataDeletionRequest,
        MetaDataDeletionStatus,
    )

    request_uuid = uuid.UUID(request_id)
    async with async_session() as session:
        stmt = select(MetaDataDeletionRequest).where(MetaDataDeletionRequest.id == request_uuid)
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is None:
            logger.warning("delete_meta_user_data: request_id=%s not found", request_id)
            return {"status": "missing", "request_id": request_id}

        if row.status != MetaDataDeletionStatus.pending:
            # Re-delivery from Celery; idempotent — don't redo work.
            return {
                "status": row.status.value,
                "request_id": request_id,
            }

        row.status = MetaDataDeletionStatus.in_progress
        await session.commit()
        await session.refresh(row)

        affected_org_ids = list(row.affected_org_ids or [])
        meta_user_id = row.meta_user_id
        confirmation_code = row.confirmation_code

    failure_reason: str | None = None
    try:
        for org_id in affected_org_ids:
            await _scrub_whatsapp_for_org(org_id=org_id)
            # Per-org audit row so an auditor can reconstruct exactly
            # which tenants the cross-org callback touched.
            try:
                from src.app.core import audit as _audit

                await _audit.log(
                    "compliance.meta_data_deletion.executed",
                    entity_type="meta_data_deletion_request",
                    entity_id=request_uuid,
                    org_id=org_id,
                    after={
                        "confirmation_code": confirmation_code,
                        "meta_user_id_hash": _short_hash(meta_user_id),
                    },
                )
            except Exception:
                # audit.log is best-effort by design; never abort the
                # scrub because the audit insert failed.
                logger.exception("audit.log failed during meta deletion scrub")
        await _null_meta_user_id(meta_user_id=meta_user_id)
    except Exception as exc:
        failure_reason = f"{type(exc).__name__}: {exc}"[:1024]
        logger.exception(
            "delete_meta_user_data: scrub failed for request %s",
            request_id,
        )

    async with async_session() as session:
        refresh_stmt = select(MetaDataDeletionRequest).where(
            MetaDataDeletionRequest.id == request_uuid
        )
        row = (await session.execute(refresh_stmt)).scalar_one()
        if failure_reason:
            row.status = MetaDataDeletionStatus.failed
            row.failure_reason = failure_reason
        else:
            row.status = MetaDataDeletionStatus.completed
            row.completed_at = _utc_now()
        await session.commit()

    # Terminal audit event — fires once per request, against any one of
    # the affected orgs (audit.log requires an org_id; we pick the
    # first as the representative tenant for the completion record).
    try:
        from src.app.core import audit as _audit

        action = (
            "compliance.meta_data_deletion.failed"
            if failure_reason
            else "compliance.meta_data_deletion.completed"
        )
        await _audit.log(
            action,
            entity_type="meta_data_deletion_request",
            entity_id=request_uuid,
            org_id=(affected_org_ids[0] if affected_org_ids else None),
            after={
                "confirmation_code": confirmation_code,
                "affected_org_count": len(affected_org_ids),
                "failure_reason": failure_reason,
            },
        )
    except Exception:
        logger.exception("terminal audit.log failed for meta deletion")

    return {
        "status": "failed" if failure_reason else "completed",
        "request_id": request_id,
        "affected_orgs": len(affected_org_ids),
    }


async def _scrub_whatsapp_for_org(*, org_id: uuid.UUID) -> None:
    """Null out message content on every WhatsApp conversation in this
    org. Bypasses ORM tenant filter via raw SQL because the Celery
    task has no RequestContext set, and pushing one just for an
    UPDATE is heavier than the typed SQL below.

    Conversation rows survive (the unread-count + last_message_at
    columns remain so the inbox doesn't crash) but their content is
    gone. The external_id is replaced with a sentinel that can't
    collide with a real phone number so the natural-key lookup
    ``(channel, external_id)`` won't reuse the row on a future inbound."""
    from sqlalchemy import text as sql_text

    async with async_session() as session:
        await session.execute(
            sql_text(
                """
                UPDATE tbl_messages
                SET text = NULL,
                    payload = '{}'::jsonb,
                    attachments = '[]'::jsonb
                WHERE org_id = :org_id
                  AND conversation_id IN (
                      SELECT id FROM tbl_conversations
                      WHERE org_id = :org_id
                        AND channel = 'whatsapp'
                  )
                """
            ),
            {"org_id": str(org_id)},
        )
        await session.execute(
            sql_text(
                """
                UPDATE tbl_conversations
                SET external_id = '<deleted-' || id::text || '>'
                WHERE org_id = :org_id
                  AND channel = 'whatsapp'
                  AND external_id NOT LIKE '<deleted-%'
                """
            ),
            {"org_id": str(org_id)},
        )
        await session.commit()


async def _null_meta_user_id(*, meta_user_id: str) -> None:
    """Strip the Meta identity off every Integration row that matched.
    A future ES reconnect will mint a fresh identity, so the same
    deletion request won't apply twice."""
    from sqlalchemy import text as sql_text

    async with async_session() as session:
        await session.execute(
            sql_text(
                """
                UPDATE tbl_integrations
                SET meta_user_id = NULL
                WHERE meta_user_id = :meta_user_id
                """
            ),
            {"meta_user_id": meta_user_id},
        )
        await session.commit()


def _short_hash(value: str) -> str:
    """SHA-256 of the Meta user_id, truncated, for audit logs. The
    full Meta user_id is itself PII; the hash makes audit rows
    reconstructable for forensics without re-leaking the identity."""
    import hashlib as _hashlib

    return _hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _utc_now():
    from datetime import datetime as _dt

    return _dt.now(UTC)


# --- Messenger + Instagram Direct DMs (Meta Messaging Platform) --------


@_shared_task(
    name="src.app.core.integrations.meta.tasks.process_meta_message",
    autoretry_for=(ConnectionError, TimeoutError),
    max_retries=5,
    retry_backoff=5,
    retry_backoff_max=3600,
    retry_jitter=True,
)
def process_meta_message(payload: dict[str, Any]) -> dict[str, Any]:
    """Sync entrypoint for Messenger + IG Direct inbound events.

    `payload` shape (built by the webhook receiver):
      ``{"channel": "facebook" | "instagram",
         "endpoint_id": "<page_id or ig_business_id>",
         "event": <meta messaging event object>}``
    """
    return asyncio.run(process_meta_message_async(payload=payload))


async def process_meta_message_async(
    *,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Resolve endpoint_id → (org_id, page_token), push tenant context,
    and hand the event to the conversations engine.

    The Facebook + Instagram adapters share the exact same envelope
    shape (Meta's Messaging Platform is unified), so both channels
    route through the same lookup path — the adapter parses the event
    into an :class:`InboundMessage` and the conversations service
    persists it.
    """
    channel_name = payload.get("channel")
    endpoint_id = payload.get("endpoint_id")
    event = payload.get("event")

    if (
        channel_name not in ("facebook", "instagram")
        or not endpoint_id
        or not isinstance(event, dict)
    ):
        logger.warning("process_meta_message: malformed payload %r", payload)
        return {"status": "dlq", "reason": "malformed_payload"}

    async with async_session() as session:
        mapping = await _load_page_token_unscoped(session, str(endpoint_id))
    if mapping is None:
        # No cached token for this endpoint — either the Page was
        # unsubscribed after Meta queued the delivery, or the IG
        # Business Account isn't linked to any of our tracked Pages.
        logger.warning(
            "process_meta_message: no cached token for endpoint=%s (channel=%s)",
            endpoint_id,
            channel_name,
        )
        return {"status": "dlq", "reason": "no_page_token"}

    org_id, _integration_id, _page_token = mapping

    from src.app.core.conversations.models import ConversationChannel
    from src.app.core.conversations.service import receive_webhook

    channel = (
        ConversationChannel.instagram
        if channel_name == "instagram"
        else ConversationChannel.facebook
    )

    ctx_token = set_context(RequestContext(org_id=org_id, user_id=None))
    try:
        async with async_session() as session:
            # `received_via_phone_id` is repurposed here as
            # "channel-side inbox endpoint id" — for Messenger this is
            # the Page ID, for Instagram the IG Business Account ID.
            # The FB/IG adapters read it back on send() to look up the
            # right Page-access token.
            msg = await receive_webhook(
                session,
                channel=channel,
                payload=event,
                received_via_phone_id=str(endpoint_id),
            )
    finally:
        reset_context(ctx_token)

    return {
        "status": "created" if msg is not None else "reaction_or_noop",
        "message_id": str(msg.id) if msg is not None else None,
    }


__all__ = [
    "HAS_CELERY",
    "delete_meta_user_data",
    "delete_meta_user_data_async",
    "delete_meta_user_data_async_task",
    "process_meta_lead",
    "process_meta_lead_async",
    "process_meta_message",
    "process_meta_message_async",
]
