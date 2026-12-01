"""Names → keys rules in `shared/identifiers.py` (`tasks/auto-keys/` D2)."""

from __future__ import annotations

import pytest

from src.app.shared.identifiers import (
    key_from_label,
    label_identity,
    normalize_label,
    pick_free_key,
)

_EVENT_RESERVED = ("user_", "lead_", "contact_", "whatsapp_")


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Visa expired", "visa_expired"),
        ("Café Owner!", "cafe_owner"),
        ("  Budget (₹)  ", "budget"),
        ("2nd phone", "field_2nd_phone"),
        ("2025", "field_2025"),
        ("X", "field_x"),
        ("वीज़ा समाप्त", "field"),
        ("!!!", "field"),
        ("Straße", "strasse"),
    ],
)
def test_key_from_label(label: str, expected: str) -> None:
    assert key_from_label(label, fallback="field", max_length=50) == expected


def test_reserved_prefix_gets_fallback_in_front() -> None:
    assert (
        key_from_label(
            "Lead lost", fallback="event", max_length=64, reserved_prefixes=_EVENT_RESERVED
        )
        == "event_lead_lost"
    )


def test_a_bare_reserved_word_also_gets_fallback_in_front() -> None:
    """`lead` would become `lead_2` on a collision, which is reserved."""
    assert (
        key_from_label("Lead", fallback="event", max_length=64, reserved_prefixes=_EVENT_RESERVED)
        == "event_lead"
    )
    assert (
        key_from_label("Leader", fallback="event", max_length=64, reserved_prefixes=_EVENT_RESERVED)
        == "leader"
    )


def test_fallback_prefix_is_applied_before_the_cap() -> None:
    key = key_from_label(
        "Lead " + "x" * 123, fallback="event", max_length=64, reserved_prefixes=_EVENT_RESERVED
    )
    assert key.startswith("event_lead_")
    assert len(key) <= 64


def test_names_that_compare_equal_yield_the_same_key() -> None:
    for variant in ("STRASSE", "Straße", "  strasse "):
        assert key_from_label(variant, fallback="field", max_length=50) == "strasse"


@pytest.mark.parametrize(
    "variant",
    ["Visa expiry", "VISA EXPIRY", "Visa  expiry", " visa\texpiry ", "Visa ex​piry", "visa expiry"],
)
def test_label_identity_ignores_case_spacing_and_invisible_characters(variant: str) -> None:
    assert label_identity(variant) == "visa expiry"


def test_normalize_label_keeps_case_and_may_return_empty() -> None:
    assert normalize_label("  Visa \t Expiry​ ") == "Visa Expiry"
    assert normalize_label("​‎") == ""


def test_pick_free_key_returns_first_free_suffix() -> None:
    assert pick_free_key("budget", set(), max_length=50) == "budget"
    assert pick_free_key("budget", {"budget", "budget_2"}, max_length=50) == "budget_3"


def test_pick_free_key_stays_within_cap_past_three_digit_suffixes() -> None:
    base = "a" * 50
    taken: set[str] = set()
    for _ in range(1000):
        taken.add(pick_free_key(base, taken, max_length=50))
    assert len(taken) == 1000
    assert all(len(key) <= 50 for key in taken)
    assert f"{'a' * 45}_1000" in taken
