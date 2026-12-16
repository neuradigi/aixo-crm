"""Email-render helpers — context builder + template renderer.

These functions used to live in ``core/email_templates/service.py``;
Step 10 of ``tasks/template-library`` moved them here so the email-
sequences scheduler + any future automation/workflow caller has a
shared dependency-light path that renders against a real contact +
optional lead.

``build_context`` loads the contact (required), optional lead,
sender, org and folds them into the nested dict the variable engine
consumes. ``render_email_template`` substitutes the subject + body
on a :class:`MessageTemplate` row using the shared strict renderer
from :mod:`core.templates.variables`.

The strict renderer (``render`` — raises ``MissingVariable``) is the
right choice here because the email-sequences scheduler treats a
missing variable as a permanent skip with a clear "render_failed"
skip-reason. The lenient ``resolve`` is reserved for automation
triggers / previews where partial payloads are normal.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.contacts import data_access as contacts_da
from src.app.core.contacts.models import Contact
from src.app.core.leads.models import Lead
from src.app.core.templates.models import MessageTemplate
from src.app.core.templates.variables import MissingVariable, extract_variable_paths, render
from src.app.core.tenants.models import Organization

# The paths `build_context` provides when a lead is passed (the follow-up
# auto-send always passes one). Keep in step with the dicts it builds.
# `custom_data.*` keys vary per record, so any key under them counts.
EMAIL_CONTEXT_PATHS: frozenset[str] = frozenset(
    {
        *(
            f"contact.{key}"
            for key in ("id", "first_name", "last_name", "full_name", "email", "phone", "source")
        ),
        *(f"user.{key}" for key in ("first_name", "last_name", "full_name", "email", "signature")),
        *(f"sender.{key}" for key in ("name", "email", "role", "signature")),
        "org.name",
        "org.support_email",
        *(
            f"lead.{key}"
            for key in ("id", "title", "value", "status", "source", "score", "estimated_value")
        ),
    }
)
_CUSTOM_DATA_ROOTS = ("contact.custom_data.", "lead.custom_data.")


def unfillable_email_paths(template: MessageTemplate) -> list[str]:
    """Variables in ``template``'s subject, text or HTML that
    :func:`build_context` does not provide — the strict render would
    fail on any of them. Sorted; empty when every variable fills."""
    paths: set[str] = set()
    for text in (template.subject, template.body_text, template.body_html):
        paths.update(extract_variable_paths(text or ""))
    return sorted(
        path
        for path in paths
        if path not in EMAIL_CONTEXT_PATHS and not path.startswith(_CUSTOM_DATA_ROOTS)
    )


async def build_context(
    session: AsyncSession,
    *,
    org: Organization | None,
    contact_id: uuid.UUID,
    lead_id: uuid.UUID | None = None,
    sender_user_id: uuid.UUID | None = None,
    sender_first_name: str | None = None,
    sender_last_name: str | None = None,
    sender_email: str | None = None,
    sender_signature: str | None = None,
    contact: Contact | None = None,
    lead: Lead | None = None,
) -> dict[str, Any]:
    """Load the contact (required), optional lead, sender, org and
    fold them into the nested dict the variable engine consumes.

    Raises HTTP 404 when ``contact_id`` doesn't resolve in the
    current org. A missing lead is not fatal — the variable engine
    surfaces ``MissingVariable`` at render time if the template
    actually references a ``lead.*`` path.

    A batch sender (campaigns) passes the ``contact`` / ``lead`` rows
    it already loaded for the whole batch, so building one recipient's
    context costs no query.
    """
    if contact is None:
        contact = await contacts_da.get_contact(session, contact_id)
    if contact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contact {contact_id} not found.",
        )

    if lead is None and lead_id is not None:
        lead = (await session.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()

    full_name = (
        getattr(contact, "full_name", None)
        or " ".join(
            x
            for x in (
                getattr(contact, "first_name", None),
                getattr(contact, "last_name", None),
            )
            if x
        )
        or contact.email
        or ""
    )

    sender_full = " ".join(x for x in (sender_first_name, sender_last_name) if x) or (
        sender_email or ""
    )

    # Contacts store one ``full_name``; first / last are its first word
    # and the rest, so "Hi {{contact.first_name}}" greets "Asha".
    name_parts = (getattr(contact, "full_name", None) or "").split(None, 1)
    contact_dict: dict[str, Any] = {
        "id": str(contact.id),
        "first_name": getattr(contact, "first_name", None) or (name_parts[0] if name_parts else ""),
        "last_name": getattr(contact, "last_name", None)
        or (name_parts[1] if len(name_parts) > 1 else ""),
        "full_name": full_name,
        "email": contact.email or "",
        "phone": getattr(contact, "phone", None) or "",
        "source": getattr(contact, "source", None) or "",
        "custom_data": dict(getattr(contact, "custom_data", None) or {}),
    }

    context: dict[str, Any] = {
        "contact": contact_dict,
        # `user.*` namespace — what most templates from the seeded
        # registry reference. `sender.*` kept as an alias for older
        # email templates that pre-date the user-side rename.
        "user": {
            "first_name": sender_first_name or "",
            "last_name": sender_last_name or "",
            "full_name": sender_full,
            "email": sender_email or "",
            "signature": sender_signature or "",
        },
        "sender": {
            "name": sender_full,
            "email": sender_email or "",
            "role": "",
            "signature": sender_signature or "",
        },
        "org": {
            "name": getattr(org, "name", "") if org else "",
            "support_email": getattr(org, "support_email", "") if org else "",
        },
    }
    if lead is not None:
        context["lead"] = {
            "id": str(lead.id),
            "title": getattr(lead, "title", None) or "",
            "value": getattr(lead, "value", None),
            # Enum columns render as their plain value ("meta_ads"), not
            # the Python enum repr.
            "status": _plain(getattr(lead, "status", None)),
            "source": _plain(getattr(lead, "source", None)),
            "score": getattr(lead, "lead_score", None),
            "estimated_value": getattr(lead, "budget", None),
            "custom_data": dict(getattr(lead, "custom_data", None) or {}),
        }
    return context


def _plain(value: Any) -> str:
    """An enum's value, any other value as text, ``None`` as empty."""
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def render_email_template(
    template: MessageTemplate,
    context: dict[str, Any],
) -> dict[str, str]:
    """Render an email template's subject + body against ``context``.

    Returns ``{subject, body_html, body_text}`` — same shape the old
    ``email_templates.render_template`` produced so the
    email-sequences scheduler (and any other caller migrated from
    that path) can swap to this helper without touching its own
    structure.

    ``body_text`` is the autoescape-off rendering of the template's
    ``body_text``. ``body_html`` is the autoescape-on rendering of the
    template's own ``body_html`` (its designed email) when it has one,
    else of ``body_text`` — the same choice campaigns make, so the
    email sender's multipart/alternative HTML part carries the design
    and the plain part the text.
    """
    subject_src = template.subject or ""
    body_src = template.body_text or ""
    html_src = template.body_html or body_src
    try:
        subject = render(subject_src, context, autoescape=True) if subject_src else ""
        body_html = render(html_src, context, autoescape=True)
        body_text = render(body_src, context, autoescape=False)
    except MissingVariable as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Cannot render template — missing variables: "
                f"{exc.paths}. Pass a context that provides every "
                "referenced path (`lead_id` is often the culprit)."
            ),
        ) from exc
    return {
        "subject": subject,
        "body_html": body_html,
        "body_text": body_text,
    }


__all__ = [
    "EMAIL_CONTEXT_PATHS",
    "build_context",
    "render_email_template",
    "unfillable_email_paths",
]
