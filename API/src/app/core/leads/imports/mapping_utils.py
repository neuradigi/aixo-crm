"""Pure helpers shared by every mapped-intake path.

Bulk CSV import and the ad-platform workers (Meta / Google lead forms)
map raw answers onto the same `contact.*` / `lead.*` / `custom_data.*`
target vocabulary (see :mod:`targets`). These helpers turn those raw
strings into the typed values the lead and contact schemas accept.
No database access.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any, Protocol


class _Stage(Protocol):
    key: str
    name: str


def split_custom_data(
    mapped: dict[str, Any],
    contact_keys: set[str],
    lead_keys: set[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bucket `custom_data.<key>` entries into (contact, lead) by which
    entity defines each field. A key defined on both lands in both.
    Empty / null values are skipped so optional fields stay unset."""
    contact_custom: dict[str, Any] = {}
    lead_custom: dict[str, Any] = {}
    for crm_key, value in mapped.items():
        if not crm_key.startswith("custom_data."):
            continue
        if value is None or value == "":
            continue
        cf_key = crm_key[len("custom_data.") :]
        if cf_key in contact_keys:
            contact_custom[cf_key] = value
        if cf_key in lead_keys:
            lead_custom[cf_key] = value
    return contact_custom, lead_custom


def coerce_decimal(value: str | None) -> Decimal | None:
    """Parse a money-ish string into a Decimal. None on blank; raises
    on parse failure."""
    if value is None or value == "":
        return None
    cleaned = value.replace(",", "").replace("₹", "").strip()
    return Decimal(cleaned)


def coerce_date(value: str | None) -> date | None:
    """Parse YYYY-MM-DD (or ISO with time) into a `date`. None on
    blank; raises ValueError on malformed input."""
    if value is None or value == "":
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError as exc:
        raise ValueError(f"invalid date {value!r} (expected YYYY-MM-DD)") from exc


def build_stage_lookup(stages: Iterable[_Stage]) -> dict[str, str]:
    """Case-insensitive map from a stage's key or display name to its
    canonical key, so "Won", "WON" and "won" all resolve."""
    lookup: dict[str, str] = {}
    for stage in stages:
        lookup[stage.key.strip().lower()] = stage.key
        lookup[stage.name.strip().lower()] = stage.key
    return lookup


__all__ = ["build_stage_lookup", "coerce_date", "coerce_decimal", "split_custom_data"]
