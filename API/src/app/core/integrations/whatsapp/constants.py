"""Meta's WhatsApp template vocabulary → ours, in one place.

Every path that writes what Meta says about a template — the status
webhook, the per-template sync, the background sweeps, Settings → *Sync
templates* and the templates page's Sync Status button — reads these
maps through :mod:`template_sync_service`, so they can't disagree.
"""

from __future__ import annotations

from typing import get_args

from src.app.core.integrations.whatsapp.models import WhatsAppTemplateSubmissionStatus
from src.app.core.integrations.whatsapp.schemas import WhatsAppQualityRating
from src.app.core.templates.models import TemplateCategory, TemplateExternalStatus

_WA = WhatsAppTemplateSubmissionStatus
_CENTRAL = TemplateExternalStatus

# Meta's template status (the webhook ``event`` or the Graph object's
# ``status``, upper-cased) → (WhatsApp row ``submission_status``, central
# ``external_status``). A status missing here is ignored, never guessed.
# FLAGGED / IN_APPEAL / DISABLED surface as rejected so the operator gets
# the same "fix and resubmit" path.
META_TEMPLATE_STATUS: dict[str, tuple[WhatsAppTemplateSubmissionStatus, TemplateExternalStatus]] = {
    "APPROVED": (_WA.approved, _CENTRAL.approved),
    "REJECTED": (_WA.rejected, _CENTRAL.rejected),
    "FLAGGED": (_WA.rejected, _CENTRAL.rejected),
    "IN_APPEAL": (_WA.rejected, _CENTRAL.rejected),
    "DISABLED": (_WA.disabled, _CENTRAL.rejected),
    "PAUSED": (_WA.paused, _CENTRAL.paused),
    "PENDING": (_WA.pending_review, _CENTRAL.pending),
    "PENDING_DELETION": (_WA.pending_review, _CENTRAL.pending),
}

# Meta's template category → the library's send-classification category
# (drives the send guard's consent / quiet-hours rules).
META_CATEGORY_TO_LIBRARY: dict[str, TemplateCategory] = {
    "MARKETING": TemplateCategory.marketing,
    "UTILITY": TemplateCategory.transactional,
    "AUTHENTICATION": TemplateCategory.transactional,
}

# The quality ratings Meta reports for a template; anything else is
# dropped rather than stored.
TEMPLATE_QUALITY_SCORES: frozenset[str] = frozenset(get_args(WhatsAppQualityRating))
