"""Exceptions shared by the WhatsApp template read paths."""

from __future__ import annotations


class MetaUnavailable(Exception):
    """Meta's Graph API failed, or answered in a shape we can't read, while
    we were reading template data. Callers map it to a 502 with a fixed
    message — Meta's own text is logged, never returned to the client."""
