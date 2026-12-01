"""Pure helpers for the integrations module (no DB access).

Ad-platform payload parsing shared by the Google ingest worker and the
failed-lead-imports (DLQ) view, plus the plain-language reason shown to
Owners for each failed import.
"""

from __future__ import annotations

from typing import Any

# Google Lead Form `column_id`s (or `column_name`s upper-snaked when a
# payload omits the id) that carry the lead's contact details.
_GOOGLE_NAME_COLUMNS = ("FULL_NAME",)
_GOOGLE_EMAIL_COLUMNS = ("EMAIL", "USER_EMAIL", "WORK_EMAIL")
_GOOGLE_PHONE_COLUMNS = ("PHONE_NUMBER", "USER_PHONE", "WORK_PHONE")

_PLATFORM_LABELS = {"google_ads": "Google Ads", "meta_ads": "Meta Ads"}


def google_form_id(payload: dict[str, Any]) -> str | None:
    """Google sends `form_id` at top level (newer Ads payloads also
    use `lead_form_id`). Accept either; None if absent."""
    for key in ("form_id", "lead_form_id"):
        v = payload.get(key)
        if v is not None:
            return str(v)
    return None


def google_lead_id(payload: dict[str, Any]) -> str | None:
    """Google calls this `lead_id`. The idempotency check (and the
    partial UNIQUE index in migration 0049) depends on this being
    stable for a given lead — Google's docs guarantee it is."""
    v = payload.get("lead_id")
    return str(v) if v is not None else None


def _google_columns(payload: dict[str, Any]) -> dict[str, str]:
    """`user_column_data: [{column_id, column_name, string_value}]` →
    `{COLUMN_ID: value}`, skipping blank answers."""
    columns: dict[str, str] = {}
    for entry in payload.get("user_column_data") or []:
        if not isinstance(entry, dict):
            continue
        key = entry.get("column_id") or entry.get("columnId")
        if not key:
            label = entry.get("column_name") or entry.get("columnName") or ""
            key = label.strip().upper().replace(" ", "_")
        value = entry.get("string_value") or entry.get("stringValue")
        if key and isinstance(value, str) and value.strip():
            columns[str(key)] = value.strip()
    return columns


def _first(columns: dict[str, str], keys: tuple[str, ...]) -> str | None:
    return next((columns[k] for k in keys if k in columns), None)


def dlq_lead_summary(provider: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Who the failed lead is, as far as the stored payload tells us.

    Google payloads carry the submitted answers, so name / email /
    phone are available. Meta's `leadgen` webhook only carries ids —
    the answers are fetched from the Graph API during import — so a
    failed Meta lead has its lead and form ids only."""
    if provider == "google_ads":
        columns = _google_columns(payload)
        name = _first(columns, _GOOGLE_NAME_COLUMNS)
        if name is None:
            parts = [columns.get("FIRST_NAME"), columns.get("LAST_NAME")]
            name = " ".join(p for p in parts if p) or None
        return {
            "name": name,
            "email": _first(columns, _GOOGLE_EMAIL_COLUMNS),
            "phone": _first(columns, _GOOGLE_PHONE_COLUMNS),
            "external_lead_id": google_lead_id(payload),
            "external_form_id": google_form_id(payload),
            "is_test": payload.get("is_test") is True,
        }
    lead_id = payload.get("leadgen_id")
    form_id = payload.get("form_id")
    return {
        "name": None,
        "email": None,
        "phone": None,
        "external_lead_id": str(lead_id) if lead_id is not None else None,
        "external_form_id": str(form_id) if form_id is not None else None,
        "is_test": False,
    }


def dlq_reason(provider: str, error_message: str) -> str:
    """Plain-language reason for a failed import, keyed off the
    `error_message` prefixes the Google / Meta ingest workers write.
    Unknown messages fall back to a generic line; the raw message stays
    available on the row for support."""
    platform = _PLATFORM_LABELS.get(provider, "The ad platform")
    if error_message.startswith("no enabled subscription for form"):
        return (
            f"This lead form isn't subscribed in the CRM. Subscribe to it under "
            f"{platform} below, then retry."
        )
    if error_message == "integration row not found" or error_message.startswith(
        "integration status="
    ):
        return f"{platform} wasn't connected when this lead arrived. Reconnect it, then retry."
    if error_message.startswith("no cached Page token"):
        return (
            "The Facebook Page this lead came from isn't subscribed. Subscribe to the Page "
            "under Meta Ads below, then retry."
        )
    if error_message.startswith("failed to fetch leadgen"):
        return (
            "Meta didn't return this lead's details. The lead may have been deleted, or the "
            "Page's access was removed."
        )
    if error_message.startswith("payload missing"):
        return f"{platform} sent incomplete lead data, so it can't be imported."
    return "Something went wrong while saving this lead. Retry, or contact support if it keeps failing."
