"""Cross-cutting input validators shared by API endpoints and CSV imports.

Pure functions — no DB access, no framework dependency. Each validator
returns the normalised value on success and raises `ValidationError` with
a human-readable `reason` on failure. The same reason strings are
mirrored in `app/src/app/shared/validators/custom-validators.ts` so form
errors and `errors.csv` rows read identically.

Rule matrix (locked in tasks/application-updates/step-1-shared-validators.md):

- name     letters / spaces / . - '        2–100 chars, trimmed (staff / account names)
- contact  any language, digits, punctuation  1–255 chars once whitespace is collapsed
  name     (customer names everywhere)        and control characters are dropped
- email    RFC-lite, must have @ and .     max 254, lowercased on return
- phone    E.164 with mandatory `+<code>`  8–15 digits after `+`, separators stripped
- password 8–128 chars with upper, lower, digit, special
- url      http(s):// only                  max 2048, non-empty host

The regex character classes are duplicated in the frontend counterpart;
`tests/shared/test_validators.py::test_frontend_backend_patterns_sync`
reads the TS source and asserts behavioural parity on a shared matrix
so the two sides can never silently drift.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Reason strings (mirrored verbatim in custom-validators.ts REASON)
# ---------------------------------------------------------------------------

REASON_REQUIRED_MISSING = "required field missing"
REASON_INVALID_EMAIL = "invalid email format"
REASON_INVALID_PHONE = "phone must include country code (e.g. +919876543210)"
REASON_INVALID_NAME = "name contains disallowed characters"
REASON_CONTACT_NAME_TOO_LONG = "name must be at most 255 characters"
REASON_WEAK_PASSWORD = "password must be 8–128 chars with upper, lower, digit, and special"
REASON_INVALID_URL = "invalid URL"


# ---------------------------------------------------------------------------
# Patterns (character classes match custom-validators.ts on the frontend)
# ---------------------------------------------------------------------------

NAME_RE = re.compile(r"^[A-Za-zÀ-ÿ' .\-]{2,100}$")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
# E.164 with mandatory country code: leading `+`, a non-zero
# country-code digit, then 7–14 more digits (15 max total after `+`).
# The customer supplies the country code — no auto-prepend anywhere.
PHONE_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")
URL_RE = re.compile(r"^https?://[^\s]+$")

_PHONE_SEPARATORS_RE = re.compile(r"[\s()\-]")
_WHITESPACE_RUN_RE = re.compile(r"\s+")

CONTACT_NAME_MAX = 255
EMAIL_MAX = 254
URL_MAX = 2048
PASSWORD_MIN = 8
PASSWORD_MAX = 128


# ---------------------------------------------------------------------------
# Exception
# ---------------------------------------------------------------------------


@dataclass
class ValidationError(ValueError):
    """Raised by the validators when input fails a rule.

    Carries the human-readable `reason` for direct inclusion in an
    `ImportRowError` or an HTTP 4xx response body.
    """

    reason: str
    value: str | None = None

    def __post_init__(self) -> None:
        super().__init__(self.reason)


# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


def validate_name(value: str) -> str:
    """Return the trimmed name if it matches the allowed character set."""
    trimmed = (value or "").strip()
    if not NAME_RE.match(trimmed):
        raise ValidationError(REASON_INVALID_NAME, value=value)
    return trimmed


def validate_contact_name(value: str) -> str:
    """Return a customer's name, cleaned: whitespace runs (tabs, line
    breaks) become one space, other control characters are dropped, the
    ends are trimmed. Any language, digits and punctuation are kept —
    names arrive from forms, ads, imports and WhatsApp as people typed
    them ("AB Contact 01", "राहुल शर्मा", "Asha (Mumbai)").

    One rule for every place a contact name enters the CRM, so a name
    Add contact accepts is never rejected by an import.
    """
    collapsed = _WHITESPACE_RUN_RE.sub(" ", value or "")
    cleaned = "".join(ch for ch in collapsed if unicodedata.category(ch) != "Cc").strip()
    if not cleaned:
        raise ValidationError(REASON_REQUIRED_MISSING, value=value)
    if len(cleaned) > CONTACT_NAME_MAX:
        raise ValidationError(REASON_CONTACT_NAME_TOO_LONG, value=value)
    return cleaned


def validate_email(value: str) -> str:
    """Return the lowercased, trimmed email if it matches the RFC-lite shape."""
    trimmed = (value or "").strip()
    if len(trimmed) > EMAIL_MAX or not EMAIL_RE.match(trimmed):
        raise ValidationError(REASON_INVALID_EMAIL, value=value)
    return trimmed.lower()


def validate_phone(value: str) -> str:
    """Return the E.164 phone (`+<country code><subscriber>`), stripping
    space / dash / paren separators from the input first.

    The country code is **mandatory** — a bare 10-digit input is
    rejected. `+91 98765-43210`, `+919876543210`, and `+15551234567`
    all persist as their canonical `+<digits>` form so WhatsApp / SMS
    / dedup have one wire-ready value to work against.
    """
    stripped = _PHONE_SEPARATORS_RE.sub("", value or "")
    if not PHONE_RE.match(stripped):
        raise ValidationError(REASON_INVALID_PHONE, value=value)
    return stripped


def coerce_phone_prefix(value: str | None) -> str | None:
    """Bulk-import helper — fix the two ways Excel/CSV corrupts phone
    cells before the shape validator sees them.

    1. Missing ``+`` — Excel drops the leading sign when the cell is
       typed as Number, so ``+919876543210`` re-saves as
       ``919876543210``. This helper re-adds it.
    2. Trailing fractional zeros — a cell formatted as Number with
       decimals (or stored as float) exports as ``918087646727.00`` /
       ``918087646727.0``. Phones never carry fractional digits, so a
       trailing ``.0+`` is always Excel display corruption; strip it.

    Blank / None → None (kept nullable so the import treats it as
    "no phone provided"). Non-zero fractions (``.5``, ``.25``) are
    left alone so ``validate_phone`` still rejects them as malformed
    rather than silently truncating real data. Separators inside the
    number (spaces, dashes, parens) are left alone — ``validate_phone``
    strips them at validation time.
    """
    if value is None:
        return None
    trimmed = str(value).strip()
    if not trimmed:
        return None
    trimmed = re.sub(r"\.0+$", "", trimmed)
    if trimmed.startswith("+"):
        return trimmed
    return "+" + trimmed


def validate_password_strength(value: str) -> None:
    """Raise if the password fails the length / character-class rules.

    Returns nothing on success — the caller already has the value; the
    hash is what gets persisted, not any normalised form.
    """
    if (
        not isinstance(value, str)
        or len(value) < PASSWORD_MIN
        or len(value) > PASSWORD_MAX
        or not re.search(r"[A-Z]", value)
        or not re.search(r"[a-z]", value)
        or not re.search(r"[0-9]", value)
        or not re.search(r"[^A-Za-z0-9]", value)
    ):
        raise ValidationError(REASON_WEAK_PASSWORD)


def validate_url(value: str) -> str:
    """Return the URL if it starts with http(s):// and parses to a non-empty host."""
    trimmed = (value or "").strip()
    if len(trimmed) > URL_MAX or not URL_RE.match(trimmed):
        raise ValidationError(REASON_INVALID_URL, value=value)
    try:
        parsed = urlparse(trimmed)
    except ValueError as exc:
        raise ValidationError(REASON_INVALID_URL, value=value) from exc
    if not parsed.netloc:
        raise ValidationError(REASON_INVALID_URL, value=value)
    return trimmed
