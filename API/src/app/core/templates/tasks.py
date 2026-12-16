"""Every-2-min external-status sweep Celery task
(``tasks/template-library`` Step 14).

One beat-driven task — :func:`sync_external_status_all` — iterates
every org with at least one ``pending`` or ``paused`` central
template and runs :func:`core.templates.sync_service.sync_all_pending` under
the org's RLS context. Per-org failures are logged + the loop
continues so one broken integration doesn't stall the others.

Rate-friendly: at most one Meta Graph call per pending-template per
org per 2-min tick. A typical org with 5 pending templates spends
150 calls/hour against its own WABA token — well inside Meta's
per-WABA rate limit. Only orgs with something actually pending get
touched, so the cost scales with in-flight submissions, not with
total org count.

Mirrors the celery-absent shim shape of
:mod:`core.integrations.whatsapp.health_tasks` so dev shells without
Celery installed don't break import."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

try:
    from celery import shared_task as _shared_task

    HAS_CELERY = True
except ImportError:  # pragma: no cover — celery absent in dev shells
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

        return _wrap


logger = logging.getLogger(__name__)


@_shared_task(
    name="src.app.core.templates.tasks.sync_external_status_all",
)
def sync_external_status_all() -> dict[str, Any]:
    """Beat-driven every-2-min sweep. Resolves the Meta App
    credentials from the SOPS-managed config once, then iterates
    every org with a connected WhatsApp integration AND at least one
    pending / paused central template. Per-org rollbacks on failure."""
    return asyncio.run(_sync_external_status_all_async())


async def _sync_external_status_all_async() -> dict[str, Any]:
    from src.app.core.templates.sync_service import sync_pending_for_all_orgs

    try:
        from config import META_APP_ID, WHATSAPP_APP_SECRET
    except ImportError:  # pragma: no cover — dev config missing
        logger.error("templates.sync sweep skipped: Meta credentials missing")
        return {"checked": 0, "updated": 0, "failed": 0, "skipped": True}

    if not META_APP_ID or not WHATSAPP_APP_SECRET:
        logger.error("templates.sync sweep skipped: Meta credentials empty")
        return {"checked": 0, "updated": 0, "failed": 0, "skipped": True}

    return await sync_pending_for_all_orgs(app_id=META_APP_ID, app_secret=WHATSAPP_APP_SECRET)


@_shared_task(
    name="src.app.core.templates.tasks.refresh_templates_from_meta",
)
def refresh_templates_from_meta() -> dict[str, Any]:
    """Beat-driven hourly refresh (templates-page-refresh Step 8): re-read
    every connected org's WhatsApp templates and apply status / category /
    quality, so Health stays current on approved templates even when no
    webhook arrives, and submit any preset WhatsApp template still never
    sent to Meta. Uses each org's own token for the refresh."""
    from src.app.core.templates.sync_service import refresh_all_orgs_from_meta

    return asyncio.run(refresh_all_orgs_from_meta())


@_shared_task(
    name="src.app.core.templates.tasks.submit_preset_templates",
)
def submit_preset_templates(org_id: str) -> int:
    """Right after an org connects WhatsApp: send its preset WhatsApp
    templates to Meta for approval (``external_submission.
    submit_preset_templates``). Returns how many were submitted."""
    return asyncio.run(_submit_preset_templates_async(uuid.UUID(org_id)))


async def _submit_preset_templates_async(org_id: uuid.UUID) -> int:
    from src.app.core.templates.external_submission import (
        submit_preset_templates as _submit,
    )
    from src.app.shared.context import RequestContext, reset_context, set_context
    from src.app.shared.db import async_session

    token = set_context(RequestContext(org_id=org_id, user_id=None))
    try:
        async with async_session() as session:
            return await _submit(session, org_id=org_id)
    finally:
        reset_context(token)


def queue_preset_template_submission(org_id: uuid.UUID) -> None:
    """Queue :func:`submit_preset_templates` for ``org_id``. Never raises —
    a broker hiccup must not fail the WhatsApp connect; the hourly
    template refresh submits anything still unsubmitted."""
    try:
        submit_preset_templates.delay(str(org_id))
    except Exception:
        logger.exception("templates.preset_submit enqueue failed org=%s", org_id)


__all__ = [
    "queue_preset_template_submission",
    "refresh_templates_from_meta",
    "submit_preset_templates",
    "sync_external_status_all",
]
