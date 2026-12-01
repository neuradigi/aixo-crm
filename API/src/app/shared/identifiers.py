"""Human names → stable machine keys, and the one way names are compared.

Pure functions — no DB access, no framework dependency. Custom fields and
custom events take only a name from the user; the server derives the key
(``tasks/auto-keys/`` D1/D2).

* ``normalize_label`` — the form a name is stored in.
* ``label_identity``  — the form two names are compared in.
* ``key_from_label``  — the base key a name yields.
* ``pick_free_key``   — the first of ``base``, ``base_2``, ``base_3``, …
  not already taken.

``key_from_label`` is computed from ``label_identity``, so two names a
uniqueness check treats as equal always yield the same base key.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection

# Unicode control (Cc) and format (Cf) characters: zero-width spaces and
# joiners, bidi overrides, soft hyphens. Invisible on screen, so two names
# that differ only by them must compare equal.
_INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf"})
_NON_KEY_CHARS_RE = re.compile(r"[^a-z0-9]+")


def normalize_label(text: str) -> str:
    """NFKC, invisible characters dropped, whitespace runs collapsed to
    one space, trimmed. May return ``""`` for an all-invisible input."""
    composed = unicodedata.normalize("NFKC", text)
    visible = "".join(
        ch
        for ch in composed
        if ch.isspace() or unicodedata.category(ch) not in _INVISIBLE_CATEGORIES
    )
    return " ".join(visible.split())


def label_identity(text: str) -> str:
    """Comparison form of a name: normalized, then case-folded."""
    return normalize_label(text).casefold()


def key_from_label(
    label: str,
    *,
    fallback: str,
    max_length: int,
    reserved_prefixes: tuple[str, ...] = (),
) -> str:
    """Derive a ``^[a-z][a-z0-9_]*$`` key from a human name.

    Accents fold to ASCII (``Café`` → ``cafe``); every other run of
    non-alphanumerics becomes ``_``. When the result is empty, shorter
    than two characters, starts with a digit, or starts with one of
    ``reserved_prefixes``, ``fallback`` is put in front of it
    (``2nd phone`` → ``field_2nd_phone``; a name in a non-Latin script →
    ``field``). The prefix is applied before the length cap.
    """
    ascii_only = (
        unicodedata.normalize("NFKD", label_identity(label)).encode("ascii", "ignore").decode()
    )
    base = _NON_KEY_CHARS_RE.sub("_", ascii_only).strip("_")
    if len(base) < 2 or base[0].isdigit() or base.startswith(reserved_prefixes):
        base = f"{fallback}_{base}" if base else fallback
    return base[:max_length].rstrip("_")


def pick_free_key(base: str, taken: Collection[str], *, max_length: int) -> str:
    """``base`` if free, else the first free ``base_N`` (N ≥ 2). The base
    is shortened for each suffix so the result never exceeds
    ``max_length``. Terminates within ``len(taken) + 1`` candidates."""
    if base not in taken:
        return base
    n = 2
    while True:
        suffix = f"_{n}"
        candidate = base[: max_length - len(suffix)].rstrip("_") + suffix
        if candidate not in taken:
            return candidate
        n += 1
