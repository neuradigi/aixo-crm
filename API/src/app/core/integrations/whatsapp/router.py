"""HTTP routes for the WhatsApp Business Account connect surface.

  POST /api/v1/integrations/whatsapp/connect                    → validate + store
  POST /api/v1/integrations/whatsapp/disconnect                 → null token + status
  POST /api/v1/integrations/whatsapp/test                       → ping Meta now
  GET  /api/v1/integrations/whatsapp/status                     → projection (no creds)
  GET  /api/v1/integrations/whatsapp/embedded-signup/config     → public app_id + config_id for the popup
  POST /api/v1/integrations/whatsapp/embedded-signup/exchange   → ES popup callback
  POST /api/v1/integrations/whatsapp/templates/sync             → pull Meta library
  GET  /api/v1/integrations/whatsapp/templates                  → list for picker
  GET  /api/v1/integrations/whatsapp/capacity                   → tier + remaining

Admin endpoints (connect/disconnect/test/sync/embedded-signup) gate on
`settings.integrations.manage` — Owner-only by default. The templates
LIST and capacity endpoints gate on `campaigns.read` instead — any
campaign-author needs the picker + quota banner, not just integration
admins. Encrypted credential columns NEVER appear in any response body.

The manual `/connect` endpoint is kept as the "Advanced (self-host)"
fallback for operators who want to bring their own Meta App; the
embedded-signup path is the default Intercom-style flow.
"""

from __future__ import annotations

from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from config import (
    META_APP_ID,
    WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID,
    WHATSAPP_GRAPH_API_VERSION,
)
from src.app.core.auth.dependencies import get_current_user, require_permissions
from src.app.core.conversations.adapters.whatsapp import WhatsAppNotConnected
from src.app.core.integrations.whatsapp.business_profile import (
    BusinessProfileError,
)
from src.app.core.integrations.whatsapp.business_profile import (
    get_profile as bp_get_profile,
)
from src.app.core.integrations.whatsapp.business_profile import (
    refresh_from_meta as bp_refresh_from_meta,
)
from src.app.core.integrations.whatsapp.business_profile import (
    update_profile as bp_update_profile,
)
from src.app.core.integrations.whatsapp.business_profile import (
    upload_picture as bp_upload_picture,
)
from src.app.core.integrations.whatsapp.connect import (
    MetaValidationError,
    WabaAlreadyConnected,
    WabaPhoneMismatch,
    connect_account,
    disconnect_account,
    get_active_config,
    get_status,
    test_connection,
)
from src.app.core.integrations.whatsapp.embedded_signup import (
    EmbeddedSignupNotConfigured,
    complete_embedded_signup,
)
from src.app.core.integrations.whatsapp.exceptions import MetaUnavailable
from src.app.core.integrations.whatsapp.health_service import (
    get_phone_health,
)
from src.app.core.integrations.whatsapp.health_service import (
    refresh_from_meta as health_refresh_from_meta,
)
from src.app.core.integrations.whatsapp.meta_graph_client import (
    MetaGraphError,
)
from src.app.core.integrations.whatsapp.schemas import (
    AutoReplySettingsPatch,
    AutoReplySettingsRead,
    EmbeddedSignupConfigOut,
    EmbeddedSignupExchangeIn,
    EmbeddedSignupExchangeOut,
    WhatsAppBusinessProfilePatch,
    WhatsAppBusinessProfileRead,
    WhatsAppCapacityOut,
    WhatsAppConnectIn,
    WhatsAppPhoneHealthRead,
    WhatsAppStatusOut,
    WhatsAppTemplateRead,
    WhatsAppTemplateSyncOut,
)
from src.app.core.integrations.whatsapp.status import get_send_capacity
from src.app.core.integrations.whatsapp.templates import (
    list_templates,
    sync_templates,
)
from src.app.core.users.models import User
from src.app.shared.db import get_db
from src.app.shared.rate_limit import InMemoryRateLimiter

router = APIRouter(prefix="/whatsapp", tags=["Integrations · WhatsApp"])


# Per-org rate cap on Embedded Signup exchange attempts — 5 per minute.
# Prevents code-replay loops if the popup flaps. Per-org keying (not
# per-IP) so two operators in the same org sharing the network bench
# don't lock each other out.
_es_exchange_limiter = InMemoryRateLimiter(max_hits=5, window_seconds=60.0)


def _waba_already_connected(exc: WabaAlreadyConnected) -> HTTPException:
    """409 shared by manual connect and Embedded Signup."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"code": "waba_already_connected", "message": str(exc)},
    )


@router.post("/connect", response_model=WhatsAppStatusOut)
async def connect_endpoint(
    payload: WhatsAppConnectIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permissions("settings.integrations.manage")),
) -> WhatsAppStatusOut:
    """Validate the operator-supplied credentials against Meta, then
    persist (encrypted) on success. 400 with Meta's error message on
    rejection; 422 when the phone is not the WABA's; 409 when another
    org holds the WABA."""
    try:
        projection = await connect_account(
            db,
            org_id=user.org_id,
            actor_id=user.legacy_uuid,
            payload=payload,
        )
    except MetaValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except WabaPhoneMismatch as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "waba_phone_mismatch", "message": str(exc)},
        ) from exc
    except WabaAlreadyConnected as exc:
        raise _waba_already_connected(exc) from exc
    return WhatsAppStatusOut.model_validate(projection)


@router.post("/disconnect", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_endpoint(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permissions("settings.integrations.manage")),
) -> Response:
    """Null the bearer token + flip the parent row to `disconnected`.
    404 if the org has never connected WhatsApp. Sidecar row (phone_id
    / waba_id) is retained so a future reconnect can pre-fill."""
    row = await disconnect_account(db, actor_id=user.legacy_uuid)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No WhatsApp integration found for this org.",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/test", response_model=WhatsAppStatusOut)
async def test_endpoint(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("settings.integrations.manage")),
) -> WhatsAppStatusOut:
    """Ping Meta with stored credentials. Updates `status` / `last_error`
    based on the response. 400 if Meta rejects or if WA isn't connected
    on this org."""
    try:
        projection = await test_connection(db)
    except MetaValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return WhatsAppStatusOut.model_validate(projection)


@router.get(
    "/embedded-signup/config",
    response_model=EmbeddedSignupConfigOut,
)
async def embedded_signup_config_endpoint(
    _user: User = Depends(get_current_user),
) -> EmbeddedSignupConfigOut:
    """Public-safe ES bootstrap values for the frontend popup.

    Returns `app_id` (Meta App ID — designed for browser-side
    `FB.init`), `config_id` (the ES Configuration ID controlling the
    popup feature set), and `graph_api_version` (the SDK init pin).
    None of these are secrets — they appear in the browser's network
    panel for any customer who runs the popup. We still gate on
    `get_current_user` so anonymous scrapers can't enumerate the
    deploy's Meta App identity."""
    return EmbeddedSignupConfigOut(
        app_id=META_APP_ID,
        config_id=WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID,
        graph_api_version=WHATSAPP_GRAPH_API_VERSION,
    )


@router.post(
    "/embedded-signup/exchange",
    response_model=EmbeddedSignupExchangeOut,
)
async def embedded_signup_exchange_endpoint(
    payload: EmbeddedSignupExchangeIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permissions("settings.integrations.manage")),
) -> EmbeddedSignupExchangeOut:
    """Receive the popup's `(code, phone_number_id, waba_id)` payload,
    run the Embedded Signup orchestration, and return the connected
    projection. Error mapping is pre-bound inside `MetaGraphError`
    (400 for expired code, 403 for permission, 503 for unverified
    webhook, 502 otherwise)."""
    rl = _es_exchange_limiter.check(str(user.org_id))
    if not rl.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(f"Too many connect attempts — wait {int(rl.retry_after)}s and retry."),
            headers={"Retry-After": str(int(rl.retry_after) + 1)},
        )
    try:
        result = await complete_embedded_signup(
            db,
            org_id=user.org_id,
            actor_id=user.legacy_uuid,
            code=payload.code,
            phone_number_id=payload.phone_number_id,
            waba_id=payload.waba_id,
        )
    except EmbeddedSignupNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except WabaAlreadyConnected as exc:
        raise _waba_already_connected(exc) from exc
    except MetaGraphError as exc:
        raise HTTPException(
            status_code=exc.http_status,
            detail=exc.user_message,
        ) from exc
    return EmbeddedSignupExchangeOut.model_validate(result)


@router.get("/status", response_model=WhatsAppStatusOut)
async def status_endpoint(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("settings.integrations.manage")),
) -> WhatsAppStatusOut:
    """Projection used by the Settings UI to render the WA card. Always
    returns 200 — `status='disconnected'` is the natural never-connected
    response, no 404 needed."""
    projection = await get_status(db)
    return WhatsAppStatusOut.model_validate(projection)


# --- Multi-number list (whatsapp-platform-upgrade Step 27a) ----------------


@router.get("/numbers", summary="List every connected WhatsApp phone.")
async def list_numbers_endpoint(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("conversations.read")),
) -> list[dict[str, Any]]:
    """Slim per-phone projection for the SPA's Send-From pickers +
    multi-number Settings card.

    Read gated on `conversations.read` (every staffer with composer
    access needs to enumerate options); manage-side mutations on
    these rows are still gated separately on
    `settings.integrations.manage` via the connect endpoints. Order
    matches `list_active_configs` — oldest-first, which is the
    org's default phone at index 0."""
    from src.app.core.integrations.whatsapp.connect import (
        list_active_configs,
    )

    pairs = await list_active_configs(db)
    out: list[dict[str, Any]] = []
    for index, (_integration, config) in enumerate(pairs):
        out.append(
            {
                "phone_id": config.phone_id,
                "display_phone_number": config.display_phone_number,
                "verified_name": config.verified_name,
                "waba_id": config.waba_id,
                "is_default": index == 0,
                "messaging_limit_tier": getattr(config, "messaging_limit_tier", None),
                "quality_rating": getattr(config, "quality_rating", None),
            }
        )
    return out


# --- Templates (Step 3.5.4) ---------------------------------------------


@router.post(
    "/templates/sync",
    response_model=WhatsAppTemplateSyncOut,
)
async def sync_templates_endpoint(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permissions("settings.integrations.manage")),
) -> WhatsAppTemplateSyncOut:
    """Run the full template sync with Meta (``templates.sync_templates``).
    Returns counts the Settings UI shows in a toast. 409 if the org is not
    connected — operator must connect first; 502 with a fixed message when
    Meta fails (nothing is written then)."""
    try:
        counts = await sync_templates(db, actor_id=user.legacy_uuid)
    except WhatsAppNotConnected as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except MetaUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "code": "meta_unavailable",
                "message": "Meta didn't answer the template sync. Try again in a minute.",
            },
        ) from exc
    return WhatsAppTemplateSyncOut.model_validate(counts)


@router.get(
    "/templates",
    response_model=list[WhatsAppTemplateRead],
)
async def list_templates_endpoint(
    status_filter: str | None = Query(default=None, alias="status"),
    category: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("campaigns.read")),
) -> list[WhatsAppTemplateRead]:
    """Templates for the active org, optionally filtered by status /
    category. Powers the campaign create-modal picker (Step 3.5.5)."""
    rows = await list_templates(db, status=status_filter, category=category)
    return [WhatsAppTemplateRead.model_validate(r) for r in rows]


# --- Business profile (whatsapp-platform-upgrade Step 11) ---------------


def _config_to_profile_out(config: Any) -> WhatsAppBusinessProfileRead:
    """Project a `WhatsAppAccountConfig` row → the read-shape the
    editor consumes. Order-preserving so the hours editor renders
    Monday..Sunday consistently."""
    return WhatsAppBusinessProfileRead(
        phone_id=config.phone_id,
        display_phone_number=config.display_phone_number,
        verified_name=config.verified_name,
        about=config.profile_about,
        description=config.profile_description,
        address=config.profile_address,
        email=config.profile_email,
        websites=list(config.profile_websites or []),
        vertical=config.profile_vertical,
        profile_picture_url=config.profile_picture_url,
        last_synced_at=config.profile_last_synced_at,
        business_hours=list(config.business_hours or []),
        greeting_message=config.greeting_message,
        away_message=config.away_message,
    )


@router.get(
    "/business-profile",
    response_model=WhatsAppBusinessProfileRead,
)
async def business_profile_get_endpoint(
    phone_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("whatsapp.business_profile.manage")),
) -> WhatsAppBusinessProfileRead:
    """Local mirror of the Meta business profile + CRM-side automation
    fields. On first open this triggers a one-shot Meta refresh so the
    form opens populated; subsequent opens read straight from the DB
    (the Refresh button is the explicit re-sync path).

    Step 27b — ``?phone_id=`` selects a specific connected WhatsApp
    phone; NULL falls back to the org default phone."""
    try:
        config = await bp_get_profile(db, phone_id=phone_id)
    except WhatsAppNotConnected as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _config_to_profile_out(config)


@router.patch(
    "/business-profile",
    response_model=WhatsAppBusinessProfileRead,
)
async def business_profile_patch_endpoint(
    payload: WhatsAppBusinessProfilePatch,
    phone_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permissions("whatsapp.business_profile.manage")),
) -> WhatsAppBusinessProfileRead:
    """Apply the operator's edits. Meta-bound fields push to the Graph
    API; CRM-only fields (hours / greeting / away) write straight to
    the local row. Empty patches are a no-op (no Meta call).

    Step 27b — ``?phone_id=`` selects a specific connected phone."""
    patch_dict = payload.model_dump(exclude_unset=True, mode="json")
    try:
        config = await bp_update_profile(
            db,
            actor_id=user.legacy_uuid,
            patch=patch_dict,
            phone_id=phone_id,
        )
    except WhatsAppNotConnected as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except BusinessProfileError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.user_message) from exc
    return _config_to_profile_out(config)


@router.post(
    "/business-profile/refresh",
    response_model=WhatsAppBusinessProfileRead,
)
async def business_profile_refresh_endpoint(
    phone_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("whatsapp.business_profile.manage")),
) -> WhatsAppBusinessProfileRead:
    """Pull current Meta profile values + persist to the local mirror.
    Stamps `last_synced_at` so the UI can render staleness.

    Step 27b — ``?phone_id=`` selects a specific connected phone."""
    try:
        config = await bp_refresh_from_meta(db, phone_id=phone_id)
    except WhatsAppNotConnected as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except BusinessProfileError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.user_message) from exc
    return _config_to_profile_out(config)


@router.post(
    "/business-profile/picture",
    response_model=WhatsAppBusinessProfileRead,
)
async def business_profile_picture_endpoint(
    file: UploadFile = File(...),
    phone_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permissions("whatsapp.business_profile.manage")),
) -> WhatsAppBusinessProfileRead:
    """Upload a square JPEG/PNG profile picture. Goes through Meta's
    `/media` endpoint, then attached to the profile via
    `profile_picture_handle`. The new public URL lands on the next
    refresh.

    Step 27b — ``?phone_id=`` selects a specific connected phone."""
    mime_type = (file.content_type or "").lower()
    file_bytes = await file.read()
    try:
        config = await bp_upload_picture(
            db,
            actor_id=user.legacy_uuid,
            file_bytes=file_bytes,
            mime_type=mime_type,
            phone_id=phone_id,
        )
    except WhatsAppNotConnected as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except BusinessProfileError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.user_message) from exc
    return _config_to_profile_out(config)


# --- Auto-reply settings (whatsapp-platform-upgrade Step 16) ------------


@router.get(
    "/auto-reply/settings",
    response_model=AutoReplySettingsRead,
)
async def auto_reply_settings_get_endpoint(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("whatsapp.business_profile.manage")),
) -> AutoReplySettingsRead:
    """Read the auto-reply toggles + linked templates for the active
    org. Reuses the same `WhatsAppAccountConfig` row that the
    business-profile editor reads (Step 11); the auto-reply section
    on the business-profile page edits a subset of the same record."""
    try:
        config = await bp_get_profile(db, auto_refresh=False)
    except WhatsAppNotConnected as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return AutoReplySettingsRead(
        greeting_enabled=config.greeting_enabled,
        greeting_message=config.greeting_message,
        greeting_template_id=config.greeting_template_id,
        away_enabled=config.away_enabled,
        away_message=config.away_message,
        away_template_id=config.away_template_id,
        business_hours=list(config.business_hours or []),
    )


@router.patch(
    "/auto-reply/settings",
    response_model=AutoReplySettingsRead,
)
async def auto_reply_settings_patch_endpoint(
    payload: AutoReplySettingsPatch,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permissions("whatsapp.business_profile.manage")),
) -> AutoReplySettingsRead:
    """Update the auto-reply toggles + linked templates. The router
    layer enforces the "if you enable a path, you must have a body
    OR a template" invariant — the auto-reply pipeline silently
    skips a path that's enabled but unconfigured, but the operator
    deserves to know at save time."""
    try:
        bundle = await get_active_config(db)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="WhatsApp is not connected for this org.",
        ) from None
    if bundle is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="WhatsApp is not connected for this org.",
        )
    _, config = bundle

    patch_dict = payload.model_dump(exclude_unset=True, mode="python")

    # Snapshot before changes — fed into the audit log.
    before = {
        "greeting_enabled": config.greeting_enabled,
        "greeting_message": config.greeting_message,
        "greeting_template_id": (
            str(config.greeting_template_id) if config.greeting_template_id else None
        ),
        "away_enabled": config.away_enabled,
        "away_message": config.away_message,
        "away_template_id": (str(config.away_template_id) if config.away_template_id else None),
    }

    if "greeting_enabled" in patch_dict:
        config.greeting_enabled = bool(patch_dict["greeting_enabled"])
    if "greeting_message" in patch_dict:
        config.greeting_message = patch_dict["greeting_message"] or None
    if "greeting_template_id" in patch_dict:
        config.greeting_template_id = patch_dict["greeting_template_id"]
    if "away_enabled" in patch_dict:
        config.away_enabled = bool(patch_dict["away_enabled"])
    if "away_message" in patch_dict:
        config.away_message = patch_dict["away_message"] or None
    if "away_template_id" in patch_dict:
        config.away_template_id = patch_dict["away_template_id"]

    # Boundary check — refuse to save an enabled toggle with no body
    # AND no template. The pipeline would no-op silently; the
    # operator should know at save time.
    if config.greeting_enabled and not (config.greeting_message or config.greeting_template_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Greeting is enabled but has no message text or fallback "
                "template. Add one before saving."
            ),
        )
    if config.away_enabled and not (config.away_message or config.away_template_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Away reply is enabled but has no message text or "
                "fallback template. Add one before saving."
            ),
        )

    await db.commit()
    await db.refresh(config)

    from src.app.core import audit as audit_module

    await audit_module.log(
        "integration.whatsapp.auto_reply_updated",
        entity_type="whatsapp_account",
        entity_id=config.id,
        user_id=user.legacy_uuid,
        before=before,
        after={
            "greeting_enabled": config.greeting_enabled,
            "greeting_message": config.greeting_message,
            "greeting_template_id": (
                str(config.greeting_template_id) if config.greeting_template_id else None
            ),
            "away_enabled": config.away_enabled,
            "away_message": config.away_message,
            "away_template_id": (str(config.away_template_id) if config.away_template_id else None),
        },
    )

    return AutoReplySettingsRead(
        greeting_enabled=config.greeting_enabled,
        greeting_message=config.greeting_message,
        greeting_template_id=config.greeting_template_id,
        away_enabled=config.away_enabled,
        away_message=config.away_message,
        away_template_id=config.away_template_id,
        business_hours=list(config.business_hours or []),
    )


# --- Phone health (whatsapp-platform-upgrade Step 12) -------------------


@router.get(
    "/phone-health",
    response_model=WhatsAppPhoneHealthRead,
)
async def phone_health_endpoint(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("campaigns.read")),
) -> WhatsAppPhoneHealthRead:
    """Phone-health snapshot + 30-day event timeline. Read-gated on
    `campaigns.read` (same as the capacity banner) so any campaign-
    author can see the card.

    The hourly Celery task keeps the snapshot fresh; this endpoint
    just reads. The cache may be stale for up to an hour — the UI
    shows `health_synced_at` so the operator knows."""
    try:
        payload = await get_phone_health(db)
    except WhatsAppNotConnected as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return WhatsAppPhoneHealthRead(**payload)


@router.post(
    "/phone-health/refresh",
    response_model=WhatsAppPhoneHealthRead,
)
async def phone_health_refresh_endpoint(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("campaigns.read")),
) -> WhatsAppPhoneHealthRead:
    """Force-pull fresh health values from Meta. The hourly cron is
    the routine path; this endpoint is the operator's "I just acted
    on a recovery suggestion, refresh now" affordance."""
    try:
        await health_refresh_from_meta(db)
        payload = await get_phone_health(db)
    except WhatsAppNotConnected as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return WhatsAppPhoneHealthRead(**payload)


# --- Capacity (Step 3.5.16) ----------------------------------------------


@router.get("/capacity", response_model=WhatsAppCapacityOut)
async def capacity_endpoint(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_permissions("campaigns.read")),
) -> WhatsAppCapacityOut:
    """Current Meta messaging tier + today's used quota for the active
    org. Drives the "X / Y messages remaining today" banner the
    campaign create modal renders before send (Step 3.5.16).

    Gated on `campaigns.read` (same as templates LIST) so any campaign-
    author can see the banner, not just integration admins.

    409 when WhatsApp is not connected — the modal handles that branch
    by hiding the banner entirely and falling back to the existing
    "connect WhatsApp first" empty state."""
    try:
        capacity = await get_send_capacity(db)
    except WhatsAppNotConnected as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return WhatsAppCapacityOut.model_validate(capacity)
