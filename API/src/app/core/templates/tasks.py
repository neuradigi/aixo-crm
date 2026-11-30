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
    webhook arrives. Uses each org's own token — no Meta App credentials."""
    from src.app.core.templates.sync_service import refresh_all_orgs_from_meta

    return asyncio.run(refresh_all_orgs_from_meta())


__all__ = ["refresh_templates_from_meta", "sync_external_status_all"]
