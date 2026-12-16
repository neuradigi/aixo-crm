"""Exceptions raised by the conversations module."""

from __future__ import annotations


class TemplateSendRejected(ValueError):
    """A WhatsApp template send refused before reaching Meta.

    ``code`` is a fixed machine-readable reason (``blocked``,
    ``template_not_approved``, …) for automated callers; the message is
    operator-facing. Subclasses ``ValueError`` so the inbox route's
    existing ``ValueError → 400`` mapping is unchanged.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ReplyWindowClosed(ValueError):
    """Free text (or media / buttons) on a WhatsApp chat whose customer
    last wrote 24+ hours ago, or never. Meta only delivers approved
    templates outside that window, so the send is refused before it
    reaches Meta; the inbox route answers 409 with the message."""

    def __init__(self) -> None:
        super().__init__(
            "The 24-hour reply window is closed — the customer hasn't written in the last "
            "24 hours. Send an approved template instead."
        )
