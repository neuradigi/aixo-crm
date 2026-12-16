"""Constants shared across the leads module."""

from __future__ import annotations

from src.app.core.leads.models import LeadSource

# Friendly labels for a lead's source in staff-facing text (the timeline
# "duplicate submission" note, the lead-assigned bell). Raw enum values
# ("manual", "whatsapp_flow") read like internal codes to an operator.
LEAD_SOURCE_LABELS: dict[LeadSource, str] = {
    LeadSource.manual: "manual entry",
    LeadSource.bulk_import: "bulk import",
    LeadSource.widget: "website form",
    LeadSource.google_ads: "Google Ads",
    LeadSource.meta_ads: "Meta Ads",
    LeadSource.whatsapp_flow: "WhatsApp",
    LeadSource.walk_in: "walk-in",
    LeadSource.ai_assistant: "AI assistant",
    LeadSource.chatbot: "chatbot",
}
