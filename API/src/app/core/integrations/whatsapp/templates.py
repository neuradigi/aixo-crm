"""Service layer for WhatsApp message-template sync + read.

Two responsibilities:

1. `sync_templates(session)` — the full template sync (Settings → *Sync
   templates*, the templates page's Sync Status button): read every
   template from Meta through the bounded `fetch_waba_templates`, refresh
   local rows' content, add Meta-only templates, remove rows Meta no
   longer has (never local drafts), apply status / category / quality
   through the shared `template_sync_service.apply_meta_snapshot`, and
   reconcile the central library. See its docstring for the counts.

2. `list_templates(session, status, category)` — read for the campaign
   picker (Step 3.5.5). RLS handles org scoping.

Auth model: this module decrypts the bearer token via the existing
`integrations.crypto` helper and uses it to call Meta. Plaintext lives
only inside the async function's call frame; never logged, never
returned to the API surface.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core import audit
from src.app.core.conversations.adapters.whatsapp import WhatsAppNotConnected
from src.app.core.integrations.crypto import decrypt
from src.app.core.integrations.whatsapp import data_access as wa_da
from src.app.core.integrations.whatsapp.connect import get_active_config
from src.app.core.integrations.whatsapp.exceptions import MetaUnavailable
from src.app.core.integrations.whatsapp.models import WhatsAppTemplate
from src.app.core.integrations.whatsapp.template_sync_service import (
    MetaTemplateItem,
    apply_meta_snapshot,
    finish_snapshot,
)
from src.app.core.templates import service as templates_service

logger = logging.getLogger(__name__)


HttpClientFactory = Callable[[], httpx.AsyncClient]


def _default_http_client_factory() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0)


_VARIABLE_RE = re.compile(r"\{\{(\d+)\}\}")


# --- Meta parsing --------------------------------------------------------


def _extract_components(
    components: list[dict[str, Any]],
) -> tuple[str, str | None, str | None, str | None]:
    """Pull `(body, header_type, header_text, footer_text)` out of
    Meta's `components[]`. Body is required by Meta on every approved
    template; header / footer are optional."""
    body = ""
    header_type: str | None = None
    header_text: str | None = None
    footer_text: str | None = None
    for component in components or []:
        ctype = (component.get("type") or "").upper()
        if ctype == "BODY":
            body = str(component.get("text") or "")
        elif ctype == "HEADER":
            header_type = component.get("format")
            header_text = component.get("text")
        elif ctype == "FOOTER":
            footer_text = component.get("text")
    return body, header_type, header_text, footer_text


def _count_variables(body: str) -> int:
    """Distinct `{{n}}` placeholders in the body. Same regex the picker
    + dispatch path use, so counts always agree."""
    return len({int(m) for m in _VARIABLE_RE.findall(body)})


# --- Meta API call -------------------------------------------------------

_GRAPH_HOST = "graph.facebook.com"
# Everything the full sync and the status / Health columns need.
_TEMPLATE_FIELDS = "name,language,category,status,components,id,rejected_reason,quality_score"
# Bounds one WABA read: 50 pages × 200 templates, and a wall-clock budget.
_MAX_TEMPLATE_PAGES = 50
_FETCH_DEADLINE_SECONDS = 60.0


async def fetch_waba_templates(
    *,
    waba_id: str,
    access_token: str,
    api_version: str,
    http_client_factory: HttpClientFactory = _default_http_client_factory,
) -> list[dict[str, Any]]:
    """Every template object on ``/{waba_id}/message_templates``, all pages
    read before returning — callers write nothing from a partial list.

    Follows ``paging.next`` only on Meta's Graph host (the request carries
    the bearer token), at most ``_MAX_TEMPLATE_PAGES`` pages within
    ``_FETCH_DEADLINE_SECONDS``. Any HTTP error, unreadable body, foreign
    host, page overflow or timeout raises :class:`MetaUnavailable`; Meta's
    own error text goes to the log only."""
    url = (
        f"https://{_GRAPH_HOST}/{api_version}/{waba_id}/message_templates"
        f"?limit=200&fields={_TEMPLATE_FIELDS}"
    )
    headers = {"Authorization": f"Bearer {access_token}"}
    deadline = time.monotonic() + _FETCH_DEADLINE_SECONDS
    out: list[dict[str, Any]] = []
    async with http_client_factory() as client:
        for _ in range(_MAX_TEMPLATE_PAGES):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MetaUnavailable("template list read ran past its deadline")
            try:
                response = await asyncio.wait_for(client.get(url, headers=headers), remaining)
            except (TimeoutError, httpx.HTTPError) as exc:
                raise MetaUnavailable("template list read failed") from exc
            if response.status_code >= 400:
                logger.warning(
                    "whatsapp template list read failed waba=%s: %s",
                    waba_id,
                    _extract_meta_error(response),
                )
                raise MetaUnavailable(f"Meta answered HTTP {response.status_code}")
            try:
                body = response.json()
            except ValueError as exc:
                raise MetaUnavailable("Meta answered with a non-JSON body") from exc
            if not isinstance(body, dict):
                raise MetaUnavailable("Meta answered with an unexpected shape")
            data = body.get("data") or []
            if isinstance(data, list):
                out.extend(t for t in data if isinstance(t, dict))
            paging = body.get("paging")
            next_url = paging.get("next") if isinstance(paging, dict) else None
            if not next_url:
                return out
            if urlparse(next_url).hostname != _GRAPH_HOST:
                raise MetaUnavailable("Meta's paging cursor pointed off the Graph host")
            url = next_url
    raise MetaUnavailable(f"template list has more than {_MAX_TEMPLATE_PAGES} pages")


def _extract_meta_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return f"HTTP {response.status_code}: {response.text[:200]}"
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            return err["message"]
    return f"HTTP {response.status_code}: {response.text[:200]}"


# --- Sync ----------------------------------------------------------------


async def sync_templates(
    session: AsyncSession,
    *,
    actor_id: uuid.UUID | None = None,
    http_client_factory: HttpClientFactory = _default_http_client_factory,
) -> dict[str, int]:
    """The full WhatsApp template sync — Settings → *Sync templates* and the
    templates page's Sync Status button.

    1. Read every template from Meta (all pages first).
    2. Refresh each local row's content (body / header / footer / variable
       count / components / Meta id); add rows for templates only on Meta.
    3. Remove rows Meta no longer has — only rows that were on Meta (a
       ``meta_template_id``); local drafts never sent to Meta are kept.
    4. Apply status / reason / category / quality through the shared
       ``template_sync_service.apply_meta_snapshot`` (same guards and alerts
       as the webhook), then reconcile the central library (import / link /
       clear). One commit; alerts and audit after it.

    Returns ``{added, updated, removed, total, status_changed,
    quality_changed, imported, cleared}``. Raises ``WhatsAppNotConnected``
    (no connected account / token) and ``MetaUnavailable`` (Meta failed —
    nothing written)."""
    bundle = await get_active_config(session)
    if bundle is None:
        raise WhatsAppNotConnected(
            "WhatsApp is not connected for this org. Connect it in Settings → Integrations."
        )
    integration, config = bundle
    if integration.access_token_enc is None:
        raise WhatsAppNotConnected("Stored credentials are missing; reconnect required.")

    observed_at = datetime.now(UTC)
    meta_templates = await fetch_waba_templates(
        waba_id=config.waba_id,
        access_token=decrypt(integration.access_token_enc),
        api_version=config.api_version,
        http_client_factory=http_client_factory,
    )

    existing_rows = await wa_da.list_templates_for_integration(
        session, org_id=integration.org_id, integration_id=integration.id
    )
    by_key = {(row.name, row.language): row for row in existing_rows}
    seen_keys: set[tuple[str, str]] = set()
    current_rows: list[WhatsAppTemplate] = []
    items: list[MetaTemplateItem] = []
    added = updated = 0

    for meta_row in meta_templates:
        name = meta_row.get("name")
        language = meta_row.get("language")
        if not name or not language:
            # Malformed row from Meta — skipped, the contract is best-effort.
            continue
        components = meta_row.get("components") or []
        body, header_type, header_text, footer_text = _extract_components(components)
        meta_template_id = str(meta_row["id"]) if meta_row.get("id") is not None else None
        key = (name, language)
        seen_keys.add(key)

        row = by_key.get(key)
        if row is None:
            row = wa_da.add_template(
                session,
                WhatsAppTemplate(
                    org_id=integration.org_id,
                    integration_id=integration.id,
                    name=name,
                    language=language,
                    category=str(meta_row.get("category") or "UTILITY").upper(),
                    status=str(meta_row.get("status") or "PENDING").upper(),
                    body=body,
                    header_type=header_type,
                    header_text=header_text,
                    footer_text=footer_text,
                    variable_count=_count_variables(body),
                    meta_template_id=meta_template_id,
                    meta_components=components,
                    last_synced_at=observed_at,
                ),
            )
            added += 1
        else:
            row.body = body
            row.header_type = header_type
            row.header_text = header_text
            row.footer_text = footer_text
            row.variable_count = _count_variables(body)
            row.meta_template_id = meta_template_id
            row.meta_components = components
            updated += 1
        current_rows.append(row)
        items.append(MetaTemplateItem.from_graph(meta_row))

    removed = 0
    for key, row in by_key.items():
        if key not in seen_keys and row.meta_template_id:
            await wa_da.delete_template(session, row)
            removed += 1
    await session.flush()

    result = await apply_meta_snapshot(
        session,
        org_id=integration.org_id,
        items=items,
        observed_at=observed_at,
        integration_id=integration.id,
    )
    library = await templates_service.reconcile_whatsapp_library(
        session, org_id=integration.org_id, wa_rows=current_rows
    )
    await session.commit()
    await finish_snapshot(result, actor_id=actor_id)

    await audit.log(
        "integration.whatsapp.templates_synced",
        entity_type="integration",
        entity_id=integration.id,
        user_id=actor_id,
        after={
            "added": added,
            "updated": updated,
            "removed": removed,
            "total": added + updated,
            "library_imported": library["imported"],
            "library_linked": library["linked"],
            "library_cleared": library["cleared"],
        },
    )

    return {
        "added": added,
        "updated": updated,
        "removed": removed,
        "total": added + updated,
        "status_changed": result.status_changed,
        "quality_changed": result.quality_changed,
        "imported": library["imported"],
        "cleared": library["cleared"],
    }


# --- List ----------------------------------------------------------------


async def list_templates(
    session: AsyncSession,
    *,
    status: str | None = None,
    category: str | None = None,
) -> list[WhatsAppTemplate]:
    """Templates for the active org. RLS handles org scoping; optional
    `status` / `category` filters narrow the picker view (e.g. only
    APPROVED + MARKETING for the campaign create-modal)."""
    stmt = select(WhatsAppTemplate).order_by(WhatsAppTemplate.category, WhatsAppTemplate.name)
    if status is not None:
        stmt = stmt.where(WhatsAppTemplate.status == status)
    if category is not None:
        stmt = stmt.where(WhatsAppTemplate.category == category)
    rows = (await session.execute(stmt)).scalars().all()
    return list(rows)


__all__ = [
    "list_templates",
    "sync_templates",
]
