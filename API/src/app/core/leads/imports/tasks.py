"""Celery task that drives a bulk import end-to-end.

`process_lead_import(import_id)` is enqueued by the commit-mapping
endpoint (Step 2 of the bulk-import track). It:

  1. Loads the `LeadImport` row, transitions `awaiting_mapping →
     processing`. Skips work if the row is already in a terminal state
     (idempotent — Celery retries / re-replays land cleanly).
  2. Iterates the source file via `parser.parse_rows(...)`.
  3. For each data row:
       - dedup-checks against existing contacts in the org;
       - creates a contact + lead in a SAVEPOINT;
       - row failure → push to error list, continue with the next row.
  4. Writes a per-import `errors.csv` to the storage backend.
  5. Updates the row to `completed` with `counts`.
  6. Emits `lead_imports.completed` audit event.

Catastrophic failures (file unreadable, mapping invalid at parse time)
transition the import to `failed`; the exception bubbles up so Celery
records the failure too.

Bridging to async: Celery's executor is synchronous, so the task body
uses `asyncio.run(...)` to drive the async session + service work.
This is the same pattern `src/celery/tasks.py` already uses.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import uuid
from typing import Any

try:
    from celery import shared_task as _shared_task

    HAS_CELERY = True
except ImportError:  # pragma: no cover - celery not always installed in dev
    HAS_CELERY = False

    # Fallback shim so module imports work even when celery is absent.
    # The shim's `.delay()` is a no-op — call sites that need the
    # task to run synchronously (in dev) instead await
    # `process_lead_import_async(...)` directly. See `commit_mapping`
    # in service.py for the branching.
    def _shared_task(*decorator_args: Any, **decorator_kwargs: Any):
        def _wrap(fn):
            class _Stub:
                __name__ = fn.__name__
                __doc__ = fn.__doc__

                def __call__(self, *a, **kw):
                    return fn(*a, **kw)

                def delay(self, *a, **kw):
                    return None

                def apply(self, args=None, kwargs=None, **_):
                    return fn(*(args or ()), **(kwargs or {}))

            return _Stub()

        if decorator_args and callable(decorator_args[0]) and not decorator_kwargs:
            return _wrap(decorator_args[0])
        return _wrap


from sqlalchemy import select

from src.app.core import audit
from src.app.core.activities.models import ActivityType
from src.app.core.activities.service import log as activities_log
from src.app.core.contacts.schemas import ContactCreate
from src.app.core.contacts.service import create_contact
from src.app.core.custom_fields.models import CustomFieldDefinition
from src.app.core.leads.imports.dedup import ExistingContactMatch, resolve_existing_contact
from src.app.core.leads.imports.mapping_utils import (
    build_stage_lookup,
    coerce_date,
    coerce_decimal,
    split_custom_data,
)
from src.app.core.leads.imports.models import LeadImport, LeadImportStatus
from src.app.core.leads.imports.parser import HeaderInfo, ParsedRow, parse_rows
from src.app.core.leads.ingest import ingest as ingest_lead
from src.app.core.leads.models import LeadSource
from src.app.core.leads.schemas import LeadCreate
from src.app.core.leads.service import notify_leads_assigned
from src.app.core.pipelines.service import get_pipeline_by_key
from src.app.shared import validators as shared_validators
from src.app.shared.context import RequestContext, reset_context, set_context
from src.app.shared.db import async_session
from src.app.shared.storage import assert_org_key, get_storage

logger = logging.getLogger(__name__)


_TERMINAL_STATUSES = {
    LeadImportStatus.completed,
    LeadImportStatus.failed,
    LeadImportStatus.cancelled,
}


@_shared_task(name="src.app.core.leads.imports.tasks.process_lead_import")
def process_lead_import(import_id: str) -> dict[str, Any]:
    """Celery entrypoint (sync). Bridges into the async body via
    `asyncio.run(...)` — Celery workers run with no event loop of their
    own. Call sites running inside an event loop (the dev fallback in
    `service.commit_mapping`) skip this entrypoint and await
    `process_lead_import_async(...)` directly.
    """
    return asyncio.run(process_lead_import_async(uuid.UUID(import_id)))


# --- internals --------------------------------------------------------


async def process_lead_import_async(import_id: uuid.UUID) -> dict[str, Any]:
    """Pre-flight: claim the row, set status `processing`, capture the
    fields we need for the rest of the run. Returns early with a no-op
    result if the row is gone or already terminal (idempotency)."""
    async with async_session() as session:
        row = (
            await session.execute(select(LeadImport).where(LeadImport.id == import_id))
        ).scalar_one_or_none()
        if row is None:
            logger.warning("process_lead_import: %s not found", import_id)
            return {"status": "missing"}
        if row.status in _TERMINAL_STATUSES:
            logger.info(
                "process_lead_import: %s already %s — no-op",
                import_id,
                row.status.value,
            )
            return {"status": row.status.value, "counts": row.counts or {}}
        if row.status != LeadImportStatus.mapping_committed:
            # Either still awaiting_mapping (mapping not committed yet)
            # or already processing (another worker has it). No-op so we
            # don't double-process.
            logger.info(
                "process_lead_import: %s in %s — refusing to run",
                import_id,
                row.status.value,
            )
            return {"status": row.status.value}
        org_id = row.org_id
        uploader = row.uploaded_by
        storage_path = row.storage_path
        mapping = row.mapping or {}
        row.status = LeadImportStatus.processing
        await session.commit()

    # Set tenant context so RLS authorises the worker's queries +
    # `audit.log` derives the correct org/actor without explicit kwargs.
    token = set_context(RequestContext(org_id=org_id, user_id=uploader))
    try:
        try:
            data = await get_storage().get(assert_org_key(org_id, storage_path))
            header, rows_iter = parse_rows(storage_path, data, mapping)
        except Exception as exc:
            logger.exception("process_lead_import: parse failed for %s", import_id)
            await _mark_failed(import_id, str(exc))
            raise

        try:
            counts, error_rows, skipped_rows, warning_rows, assigned = await _commit_rows(
                org_id=org_id, mapping=mapping, rows_iter=rows_iter
            )
        except Exception as exc:
            logger.exception("process_lead_import: commit failed for %s", import_id)
            await _mark_failed(import_id, str(exc))
            raise

        error_report_path: str | None = None
        if error_rows:
            error_report_path = await _write_error_csv(
                org_id=org_id,
                import_id=import_id,
                header=header,
                error_rows=error_rows,
            )

        skipped_report_path: str | None = None
        if skipped_rows:
            skipped_report_path = await _write_skipped_csv(
                org_id=org_id,
                import_id=import_id,
                header=header,
                skipped_rows=skipped_rows,
            )

        warnings_report_path: str | None = None
        if warning_rows:
            warnings_report_path = await _write_warnings_csv(
                org_id=org_id,
                import_id=import_id,
                header=header,
                warning_rows=warning_rows,
            )

        async with async_session() as session:
            row = (
                await session.execute(select(LeadImport).where(LeadImport.id == import_id))
            ).scalar_one_or_none()
            if row is None:
                return {"status": "missing"}
            row.status = LeadImportStatus.completed
            row.counts = counts
            row.error_report_path = error_report_path
            row.skipped_report_path = skipped_report_path
            row.warnings_report_path = warnings_report_path
            await session.commit()
            # One "leads assigned to you" bell per owner, not one per row.
            await notify_leads_assigned(session, org_id=org_id, lead_ids_by_owner=assigned)

        await audit.log(
            "lead_imports.completed",
            entity_type="lead_import",
            entity_id=import_id,
            after={
                "import_id": str(import_id),
                "counts": counts,
                "error_report_path": error_report_path,
                "skipped_report_path": skipped_report_path,
                "warnings_report_path": warnings_report_path,
            },
        )
        return {"status": "completed", "counts": counts}
    finally:
        reset_context(token)


async def _load_custom_field_routing(
    org_id: uuid.UUID,
) -> tuple[set[str], set[str]]:
    """Return (contact_cf_keys, lead_cf_keys) — the field_keys defined
    for each entity in this org's `custom_field_definitions`.

    Used to route mapped `custom_data.<key>` values into the right
    entity's `custom_data` dict at row-commit time. Same field_key on
    both entities is allowed — the value lands in both.
    """
    contact_keys: set[str] = set()
    lead_keys: set[str] = set()
    async with async_session() as session:
        rows = (
            await session.execute(
                select(
                    CustomFieldDefinition.field_key,
                    CustomFieldDefinition.entity_type,
                ).where(CustomFieldDefinition.entity_type.in_(("contact", "lead")))
            )
        ).all()
    for field_key, entity in rows:
        if entity == "contact":
            contact_keys.add(field_key)
        elif entity == "lead":
            lead_keys.add(field_key)
    return contact_keys, lead_keys


async def _load_leads_stage_registry() -> tuple[dict[str, str], str | None]:
    """Return ``(stage_lookup, default_stage_key)`` for the org's
    leads pipeline.

    ``stage_lookup`` is a **case-insensitive** map from a normalised
    incoming CSV value to the pipeline's canonical stage ``key``.
    Every stage contributes two entries: its ``key.lower()`` and its
    ``name.lower()``. That covers three common CSV export flavours:

      - Lowercase key exports ("won", "contacted") — Salesforce-style.
      - Display-name exports ("Won", "Contacted") — HubSpot-style,
        which is what you see in almost every hand-produced CSV.
      - Mixed case ("WON", "cOnTaCtEd") — accidental exports.

    Loaded once per import so per-row stage resolution is a dict
    lookup rather than a DB round-trip. ``default_stage_key`` is the
    first stage by ``display_order`` — the value the importer
    substitutes when a CSV row's ``lead.pipeline_stage`` cell doesn't
    fuzzy-match anything (the "fallback-to-default" behaviour HubSpot
    / Zoho ship as the operator-friendly default).

    Returns ``({}, None)`` if the org has no leads pipeline; in that
    case each per-row lead create will surface the underlying error
    the way it did pre-fallback, and no substitution is attempted.
    That's deliberate — silently mapping to "no stage" would hide a
    missing-pipeline configuration bug from the operator.
    """
    async with async_session() as session:
        pipeline = await get_pipeline_by_key(session, key="leads")
    if pipeline is None or not pipeline.stages:
        return {}, None
    # On the (unlikely) collision where one stage's name matches another's
    # key, the later stage wins — both point to a real stage either way.
    stage_lookup = build_stage_lookup(pipeline.stages)
    default_key = min(pipeline.stages, key=lambda s: s.display_order).key
    return stage_lookup, default_key


async def _commit_rows(
    *,
    org_id: uuid.UUID,
    mapping: dict[str, str | None],
    rows_iter,
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[uuid.UUID, list[uuid.UUID]],
]:
    """Walk the parsed-row iterator and create one contact+lead per row.

    Also returns the new leads by round-robin owner, so the caller sends
    each owner one summary bell when the import completes.

    Each row's writes happen in their own session/transaction so a
    single bad row doesn't roll back the batch. Three per-row buffers
    are kept:

    - ``error_rows`` — rows that raised (validation, coercion,
      missing-name, etc.). Written to ``errors.csv``.
    - ``skipped_rows`` — rows where the ingester chose to merge into
      an existing open lead instead of creating a new one. Written
      to ``skipped.csv`` so operators can see *which* rows collapsed
      and *why* (contact matched by phone/email + open lead existed).
    - ``warning_rows`` — rows the importer *did* land as leads but
      only after substituting an out-of-vocabulary value (currently:
      an unknown ``pipeline_stage`` value like "intrested" falling
      back to the pipeline's default first stage). The lead is real,
      just tagged with a "value fallback" timeline note so the
      operator can bulk-edit later. Written to ``warnings.csv``.

    Returned counts additionally include ``error_reasons`` /
    ``skipped_reasons`` / ``warning_reasons`` buckets so the result
    page can render "50× invalid date / 57× unknown pipeline_stage
    'intrested' — defaulted to 'new'"-style breakdowns without
    re-downloading the per-row CSVs.
    """
    imported = duplicates = errors = warnings = 0
    error_rows: list[dict[str, Any]] = []
    skipped_rows: list[dict[str, Any]] = []
    warning_rows: list[dict[str, Any]] = []
    error_reasons: dict[str, int] = {}
    skipped_reasons: dict[str, int] = {}
    warning_reasons: dict[str, int] = {}
    assigned: dict[uuid.UUID, list[uuid.UUID]] = {}

    # Load org-scoped registries once per import — every row reuses
    # them. Custom-field routing splits `custom_data.*` mapped cells
    # into the right entity's dict; the stage lookup is a
    # case-insensitive map from the incoming CSV value (whether it's
    # a `key` like "won" or a `name` like "Won") to the pipeline's
    # canonical stage key, so we can catch out-of-vocabulary values
    # BEFORE the leads service raises 422 — and reserve the fallback
    # + warning surface for real typos, not just casing differences.
    contact_cf_keys, lead_cf_keys = await _load_custom_field_routing(org_id)
    stage_lookup, default_stage_key = await _load_leads_stage_registry()

    for parsed in rows_iter:
        mapped = parsed.mapped
        full_name = (mapped.get("contact.full_name") or "").strip()
        # Excel drops the leading `+` when a phone cell is typed as
        # Number, so `+919876543210` re-saves as `919876543210` and
        # then fails E.164 validation. Re-add the `+` before anything
        # else touches the value — dedup + validation + persistence
        # all see the well-formed number.
        phone = shared_validators.coerce_phone_prefix(mapped.get("contact.phone"))
        email = mapped.get("contact.email")

        if not full_name:
            errors += 1
            reason = "missing required field 'contact.full_name'"
            error_rows.append(
                _make_error_row(parsed, reason, column="contact.full_name", value=None)
            )
            _bump(error_reasons, _bucket_error(reason))
            continue

        # Shared per-field shape validators. Failures don't write a
        # contact/lead — they land in errors.csv with the offending
        # column + value + reason so the operator can fix the source
        # spreadsheet in place. Same reason strings the contacts and
        # catalog imports use.
        shape_error = _validate_row_shape(parsed, full_name, email, phone)
        if shape_error is not None:
            errors += 1
            error_rows.append(shape_error)
            _bump(error_reasons, _bucket_error(shape_error["error"]))
            continue

        contact_custom, lead_custom = split_custom_data(mapped, contact_cf_keys, lead_cf_keys)

        # Resolve `pipeline_stage` against the case-insensitive
        # key+name lookup. Three outcomes:
        #   1. Fuzzy match hit ("Won"/"WON" → canonical "won"): use
        #      the canonical key, no warning. Casing differences are
        #      the norm in real CSV exports and shouldn't tag every
        #      row as a fallback.
        #   2. Real mismatch ("intrested"): substitute with the
        #      default stage AND record the substitution for the
        #      warnings panel + timeline note.
        #   3. No stage registry loaded (missing pipeline): don't
        #      substitute — let the leads service surface the config
        #      bug rather than silently mapping to "no stage".
        requested_stage = mapped.get("lead.pipeline_stage")
        stage_fallback: tuple[str, str] | None = None
        effective_stage = requested_stage
        if requested_stage:
            resolved_key = stage_lookup.get(requested_stage.strip().lower())
            if resolved_key is not None:
                effective_stage = resolved_key
            elif default_stage_key is not None:
                stage_fallback = (requested_stage, default_stage_key)
                effective_stage = default_stage_key

        try:
            async with async_session() as session:
                # Resolve contact: find-or-create. Step 6 routes the
                # final lead-creation through `ingest()`, which handles
                # the open-lead dedup + round-robin assignment uniformly
                # across all five channels.
                match = await resolve_existing_contact(
                    session, org_id=org_id, phone=phone, email=email
                )
                if match is not None:
                    contact_id = match.contact_id
                    contact_match_reason = _contact_match_reason(match)
                else:
                    contact_match_reason = "new_contact_created"
                    contact_payload = ContactCreate(
                        full_name=full_name,
                        phone=phone,
                        email=email,
                        source=mapped.get("contact.source"),
                        custom_data=contact_custom,
                    )
                    contact = await create_contact(
                        session,
                        org_id=org_id,
                        payload=contact_payload,
                        require_all_required=False,
                    )
                    contact_id = contact.id
                    # `tbl_contacts.notes` was retired (migration 0158)
                    # in favour of timeline notes — a mapped Notes
                    # column lands as an activity row on the new
                    # contact. Existing contacts are skipped so a
                    # re-import doesn't duplicate the same note.
                    notes_text = (mapped.get("contact.notes") or "").strip()
                    if notes_text:
                        await activities_log(
                            entity_type="contact",
                            entity_id=contact_id,
                            type=ActivityType.note,
                            payload={"text": notes_text, "source": "bulk_import"},
                            org_id=org_id,
                        )

                lead_payload = LeadCreate(
                    contact_id=contact_id,
                    pipeline_stage=effective_stage,
                    budget=coerce_decimal(mapped.get("lead.budget")),
                    expected_close_date=coerce_date(mapped.get("lead.expected_close_date")),
                    custom_data=lead_custom,
                    source=LeadSource.bulk_import,
                )
                result = await ingest_lead(
                    session,
                    org_id=org_id,
                    source=LeadSource.bulk_import,
                    contact_id=contact_id,
                    lead_payload=lead_payload,
                    notify_owner=False,
                )
                if result.action == "merged":
                    # `duplicates_skipped` keeps its original meaning
                    # from the operator's POV: "no new lead landed in
                    # the kanban for this row". Pre-Step-6, this fired
                    # for any contact dedup; post-Step-6, it fires
                    # when an OPEN lead already exists for the contact
                    # (which is the more precise UX intent — the
                    # existing lead got a touchpoint activity instead).
                    duplicates += 1
                    skip_bucket = _skipped_bucket(contact_match_reason)
                    _bump(skipped_reasons, skip_bucket)
                    skipped_rows.append(
                        _make_skipped_row(
                            parsed,
                            contact_match_reason=contact_match_reason,
                            matched_contact_id=str(contact_id),
                            merged_into_lead_id=str(result.lead_id),
                        )
                    )
                    # No warning fires on merged rows — the fallback
                    # substitution was moot (no new lead was created).
                else:
                    imported += 1
                    if result.assignee_id is not None:
                        assigned.setdefault(result.assignee_id, []).append(result.lead_id)
                    if stage_fallback is not None:
                        # Stamp the substitution onto the new lead's
                        # timeline + increment the warnings surface.
                        # The activity note is a permanent artefact so
                        # a rep can spot the original CSV value weeks
                        # later without re-downloading the report.
                        original_value, substituted_value = stage_fallback
                        await activities_log(
                            entity_type="lead",
                            entity_id=result.lead_id,
                            type=ActivityType.note,
                            payload={
                                "kind": "bulk_import_value_fallback",
                                "field": "pipeline_stage",
                                "original_value": original_value,
                                "substituted_value": substituted_value,
                                "text": (
                                    f"Imported with unknown pipeline_stage "
                                    f"{original_value!r} — defaulted to "
                                    f"{substituted_value!r}."
                                ),
                            },
                            org_id=org_id,
                        )
                        warnings += 1
                        _bump(
                            warning_reasons,
                            _warning_bucket_stage_fallback(
                                original=original_value,
                                substituted=substituted_value,
                            ),
                        )
                        warning_rows.append(
                            _make_warning_row(
                                parsed,
                                warning_type="pipeline_stage_fallback",
                                field="lead.pipeline_stage",
                                original_value=original_value,
                                substituted_value=substituted_value,
                                created_lead_id=str(result.lead_id),
                                created_contact_id=str(contact_id),
                            )
                        )
        except Exception as exc:
            errors += 1
            reason = _format_exc(exc)
            error_rows.append(_make_error_row(parsed, reason))
            _bump(error_reasons, _bucket_error(reason))

    return (
        {
            "imported": imported,
            "duplicates_skipped": duplicates,
            "errors": errors,
            "warnings": warnings,
            "error_reasons": error_reasons,
            "skipped_reasons": skipped_reasons,
            "warning_reasons": warning_reasons,
        },
        error_rows,
        skipped_rows,
        warning_rows,
        assigned,
    )


def _warning_bucket_stage_fallback(*, original: str, substituted: str) -> str:
    """Bucket key for the ``warning_reasons`` counter.

    Groups all substitutions of the same original CSV value under one
    label so a mistyped-once "intrested" that appears 57 times shows
    as a single "57×" line instead of 57 identical entries.
    """
    return f"unknown pipeline_stage {original!r} — defaulted to {substituted!r}"


def _make_warning_row(
    parsed: ParsedRow,
    *,
    warning_type: str,
    field: str,
    original_value: str,
    substituted_value: str,
    created_lead_id: str,
    created_contact_id: str,
) -> dict[str, Any]:
    """Build the dict the warnings CSV writer will dump as one row."""
    return {
        "row_number": parsed.row_number,
        "raw": parsed.raw,
        "warning_type": warning_type,
        "field": field,
        "original_value": original_value,
        "substituted_value": substituted_value,
        "created_lead_id": created_lead_id,
        "created_contact_id": created_contact_id,
    }


def _bump(bucket: dict[str, int], key: str) -> None:
    bucket[key] = bucket.get(key, 0) + 1


def _bucket_error(reason: str) -> str:
    """Collapse a per-row error message into a short display bucket.

    Pydantic + our own ``_coerce_*`` helpers all emit messages whose
    leading fragment is the useful part; trailing lines add stack
    context that isn't operator-actionable. Split on ' — ' (the joiner
    ``_format_exc`` uses for multi-line errors) and keep the first
    segment, capped at 80 chars, so the result page can show a
    "50× invalid date 'next' (expected YYYY-MM-DD)"-style tally.
    """
    head = reason.split(" — ", 1)[0].strip()
    return head[:80] if head else "unknown"


def _contact_match_reason(match: ExistingContactMatch) -> str:
    """Translate a dedup match record into a stable slug used in both
    the per-row CSV (``__contact_match_reason``) and the skipped_reasons
    bucket keys. Handles the "matched on both" case explicitly so
    operators can tell composite matches apart from phone-only /
    email-only dedup hits."""
    if match.matched_by_phone and match.matched_by_email:
        return "existing_contact_matched_by_phone_and_email"
    if match.matched_by_phone:
        return "existing_contact_matched_by_phone"
    if match.matched_by_email:
        return "existing_contact_matched_by_email"
    # Defensive — find_existing_contact only returns a hit when at least
    # one key matched, so we should never land here.
    return "existing_contact_matched"


def _skipped_bucket(contact_match_reason: str) -> str:
    """Human-readable bucket key for the ``skipped_reasons`` counter.

    A skipped row is always the same underlying reason ("an open lead
    already existed for this contact") — what varies is *how* we found
    the contact. Rolling both facts into one string keeps the result
    page's per-reason list a single flat readout without a nested tree.
    """
    suffix = {
        "existing_contact_matched_by_phone_and_email": " (contact matched by phone + email)",
        "existing_contact_matched_by_phone": " (contact matched by phone)",
        "existing_contact_matched_by_email": " (contact matched by email)",
    }.get(contact_match_reason, "")
    return f"open lead already exists for this contact{suffix}"


def _make_skipped_row(
    parsed: ParsedRow,
    *,
    contact_match_reason: str,
    matched_contact_id: str,
    merged_into_lead_id: str,
) -> dict[str, Any]:
    """Build the dict the skipped CSV writer will dump as one row."""
    return {
        "row_number": parsed.row_number,
        "raw": parsed.raw,
        "contact_match_reason": contact_match_reason,
        "matched_contact_id": matched_contact_id,
        "merged_into_lead_id": merged_into_lead_id,
    }


def _format_exc(exc: Exception) -> str:
    """Squeeze a Pydantic/Validation/SQL error into one error-CSV cell.

    Pydantic's multi-line format puts the failing field + reason on the
    lines AFTER the "N validation errors for X" header, so keep the
    first few lines (joined with " — ") instead of only the header.
    """
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    text = " — ".join(lines[:3]) if lines else repr(exc)
    return text[:500]


def _make_error_row(
    parsed: ParsedRow,
    message: str,
    *,
    column: str | None = None,
    value: str | None = None,
) -> dict[str, Any]:
    """Build the dict the error CSV writer will dump as one CSV row.

    `column` + `value` are optional metadata added when the shared
    per-field validators landed in the row loop — they identify *which*
    column tripped and echo back the offending value so the operator
    can fix the source spreadsheet without cross-referencing.
    """
    return {
        "row_number": parsed.row_number,
        "raw": parsed.raw,
        "column": column,
        "value": value,
        "error": message,
    }


def _validate_row_shape(
    parsed: ParsedRow,
    full_name: str,
    email: str | None,
    phone: str | None,
) -> dict[str, Any] | None:
    """Run shared name/email/phone validators against a mapped row.

    Returns the first failure as an error-row dict (ready to append to
    ``error_rows``), or ``None`` if the row passes every shape check.
    Only fields that are present get validated — optional email/phone
    that are blank sail through.
    """
    try:
        shared_validators.validate_contact_name(full_name)
    except shared_validators.ValidationError as exc:
        return _make_error_row(parsed, exc.reason, column="contact.full_name", value=full_name)

    if email:
        stripped_email = str(email).strip()
        if stripped_email:
            try:
                shared_validators.validate_email(stripped_email)
            except shared_validators.ValidationError as exc:
                return _make_error_row(
                    parsed, exc.reason, column="contact.email", value=stripped_email
                )

    if phone:
        stripped_phone = str(phone).strip()
        if stripped_phone:
            try:
                shared_validators.validate_phone(stripped_phone)
            except shared_validators.ValidationError as exc:
                return _make_error_row(
                    parsed, exc.reason, column="contact.phone", value=stripped_phone
                )

    return None


async def _write_error_csv(
    *,
    org_id: uuid.UUID,
    import_id: uuid.UUID,
    header: HeaderInfo,
    error_rows: list[dict[str, Any]],
) -> str:
    """Write the per-import errors CSV via the storage backend.

    Column order matches the source CSV exactly, then appends the four
    inspection columns operators use to fix the file in place:
    ``__row_number``, ``__column``, ``__value``, ``__error``. The
    ``__column`` + ``__value`` pair was added when the shared per-field
    validators landed in the row loop — they identify which column
    tripped and echo the offending value back. Consumers that parse
    the CSV by header (all internal callers) tolerate the new columns;
    positional parsers would break, but there are no known external
    consumers.
    """
    buf = io.StringIO()
    columns = header.columns + ["__row_number", "__column", "__value", "__error"]
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in error_rows:
        out = dict(row["raw"])
        out["__row_number"] = row["row_number"]
        out["__column"] = row.get("column") or ""
        out["__value"] = "" if row.get("value") is None else row["value"]
        out["__error"] = row["error"]
        writer.writerow(out)
    blob = buf.getvalue().encode("utf-8")

    storage_path = f"{org_id}/imports/{import_id}/errors.csv"
    await get_storage().put(storage_path, blob, content_type="text/csv")
    return storage_path


async def _write_skipped_csv(
    *,
    org_id: uuid.UUID,
    import_id: uuid.UUID,
    header: HeaderInfo,
    skipped_rows: list[dict[str, Any]],
) -> str:
    """Write the per-import "duplicates skipped" CSV via storage.

    Mirrors ``_write_error_csv`` — original column order is preserved,
    then four inspection columns are appended so an operator can trace
    *which* input row collapsed onto *which* existing lead without
    cross-referencing anything: ``__row_number``, ``__contact_match_reason``,
    ``__matched_contact_id``, ``__merged_into_lead_id``.
    """
    buf = io.StringIO()
    columns = header.columns + [
        "__row_number",
        "__contact_match_reason",
        "__matched_contact_id",
        "__merged_into_lead_id",
    ]
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in skipped_rows:
        out = dict(row["raw"])
        out["__row_number"] = row["row_number"]
        out["__contact_match_reason"] = row["contact_match_reason"]
        out["__matched_contact_id"] = row["matched_contact_id"]
        out["__merged_into_lead_id"] = row["merged_into_lead_id"]
        writer.writerow(out)
    blob = buf.getvalue().encode("utf-8")

    storage_path = f"{org_id}/imports/{import_id}/skipped.csv"
    await get_storage().put(storage_path, blob, content_type="text/csv")
    return storage_path


async def _write_warnings_csv(
    *,
    org_id: uuid.UUID,
    import_id: uuid.UUID,
    header: HeaderInfo,
    warning_rows: list[dict[str, Any]],
) -> str:
    """Write the per-import warnings CSV — one row per successful
    lead where a value fallback fired.

    Column order mirrors the source CSV, then appends six inspection
    columns so an operator can grep the substitutions without any
    cross-referencing: ``__row_number``, ``__warning_type``,
    ``__field``, ``__original_value``, ``__substituted_value``,
    ``__created_lead_id``, ``__created_contact_id``.
    """
    buf = io.StringIO()
    columns = header.columns + [
        "__row_number",
        "__warning_type",
        "__field",
        "__original_value",
        "__substituted_value",
        "__created_lead_id",
        "__created_contact_id",
    ]
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in warning_rows:
        out = dict(row["raw"])
        out["__row_number"] = row["row_number"]
        out["__warning_type"] = row["warning_type"]
        out["__field"] = row["field"]
        out["__original_value"] = row["original_value"]
        out["__substituted_value"] = row["substituted_value"]
        out["__created_lead_id"] = row["created_lead_id"]
        out["__created_contact_id"] = row["created_contact_id"]
        writer.writerow(out)
    blob = buf.getvalue().encode("utf-8")

    storage_path = f"{org_id}/imports/{import_id}/warnings.csv"
    await get_storage().put(storage_path, blob, content_type="text/csv")
    return storage_path


async def _mark_failed(import_id: uuid.UUID, error_message: str) -> None:
    """Transition the row to `failed` with a counts payload that
    carries the catastrophic error message for the UI to surface."""
    async with async_session() as session:
        row = (
            await session.execute(select(LeadImport).where(LeadImport.id == import_id))
        ).scalar_one_or_none()
        if row is None:
            return
        row.status = LeadImportStatus.failed
        row.counts = {
            "imported": 0,
            "duplicates_skipped": 0,
            "errors": 0,
            "fatal_error": error_message,
        }
        await session.commit()


__all__ = ["HAS_CELERY", "process_lead_import", "process_lead_import_async"]
