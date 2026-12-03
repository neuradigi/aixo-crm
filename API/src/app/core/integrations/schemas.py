"""Pydantic v2 schemas for the integrations API surface.

`IntegrationRead` is the public projection — **deliberately omits the
`*_enc` ciphertext columns** so tokens cannot leak via the API even if
a caller bypasses the router and serialises the SQLAlchemy row directly.

`IntegrationUpsert` is the internal write shape — used by the OAuth
callback handlers (Step 2 + 4) to pass plaintext tokens into
`service.upsert()`. It's NEVER deserialised from an HTTP body; the
router has no PUT/POST endpoint that accepts it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from config import API_BASE_URL
from src.app.core.integrations.utils import dlq_lead_summary, dlq_reason
from src.app.shared.schemas import ORMModel, PaginatedResponse, TimestampedOrgScopedOut

# Mirrors the SQLAlchemy `IntegrationProvider` / `IntegrationStatus`
# enums as Literals so schema consumers don't have to import the ORM.
IntegrationProviderLiteral = Literal["google_ads", "meta_ads", "whatsapp"]
IntegrationStatusLiteral = Literal["connected", "disconnected", "expired", "error"]


class IntegrationRead(ORMModel):
    """Row projection for `GET /api/v1/integrations`. Encrypted-token
    columns (`*_enc`) are intentionally absent — they aren't declared,
    so a router accidentally returning the raw ORM row can't leak
    ciphertext through this schema.

    `webhook_secret` IS exposed — it's the secret an admin pastes into
    the ad platform's webhook config, so they need to see it; tokens
    are different (the admin never types them anywhere). The Settings
    UI displays it inside the constructed `webhook_url`."""

    id: uuid.UUID
    org_id: uuid.UUID
    provider: IntegrationProviderLiteral
    account_id: str | None
    account_label: str | None
    token_expires_at: datetime | None
    scopes: list[str] | None
    status: IntegrationStatusLiteral
    last_error: str | None
    connected_at: datetime | None
    connected_by: uuid.UUID | None
    disconnected_at: datetime | None
    disconnected_by: uuid.UUID | None
    updated_at: datetime
    # Per-tenant webhook URL discriminator (Google) — admin pastes it
    # into the Google Ads UI. Meta uses a single env-level URL with no
    # per-tenant component; `webhook_secret` stays None for Meta rows.
    webhook_secret: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def webhook_url(self) -> str | None:
        """Provider-aware webhook URL the Settings UI surfaces.

        - `google_ads` (connected, has secret) →
          `{API_BASE_URL}/api/v1/integrations/google/webhook/v1/<secret>`.
          Admin pastes into each Google Ads Lead Form's webhook field.
        - `meta_ads` (connected) → `{API_BASE_URL}/api/v1/integrations/meta/webhook`.
          One URL per environment; admins configure it ONCE in the
          Meta app dashboard, NOT per integration (Meta's webhook
          model is push-subscription, not pull).
        - otherwise → None.
        """
        if self.provider == "google_ads" and self.webhook_secret:
            return f"{API_BASE_URL}/api/v1/integrations/google/webhook/v1/{self.webhook_secret}"
        if self.provider == "meta_ads" and self.status == "connected":
            return f"{API_BASE_URL}/api/v1/integrations/meta/webhook"
        return None


class IntegrationUpsert(BaseModel):
    """Internal write shape — passed from the OAuth callback handlers
    into `service.upsert()`. NOT exposed as an HTTP request body."""

    provider: IntegrationProviderLiteral
    account_id: str | None = Field(default=None, max_length=128)
    account_label: str | None = Field(default=None, max_length=255)
    access_token: str = Field(min_length=1)
    refresh_token: str | None = None
    token_expires_at: datetime | None = None
    scopes: list[str] = Field(default_factory=list)


class IntegrationSubscriptionRead(TimestampedOrgScopedOut):
    """Subscription row projection — what the Settings UI shows in the
    form-picker list. `field_mapping` is exposed in full so the editor
    in Step 8 can drive its UI without a second fetch.

    `pipeline_stage` (Step 10) is the per-form initial-stage override.
    NULL = fall back to the org's default first stage on ingest; set =
    the ad-webhook worker passes it through as `LeadCreate.pipeline_stage`.
    """

    id: uuid.UUID
    integration_id: uuid.UUID
    external_form_id: str
    external_form_label: str | None
    field_mapping: dict
    enabled: bool
    pipeline_stage: str | None = None
    tag_rules: dict = Field(default_factory=dict)


class IntegrationSubscriptionCreate(BaseModel):
    """Settings UI: "subscribe to this form, with this mapping".

    `field_mapping` is `{ad_field_name: "contact.full_name"}` /
    `"contact.phone"` / `"contact.email"` / `"custom_data.<key>"`
    — same target shape as the bulk-import mapping. Empty mapping is
    allowed at create time; the editor in Step 8 fills it in.

    `pipeline_stage` (Step 10) is the per-form initial-stage override.
    Length + shape match `LeadCreate.pipeline_stage`; the service layer
    validates the key against the org's leads pipeline at write time."""

    integration_id: uuid.UUID
    external_form_id: str = Field(min_length=1, max_length=128)
    external_form_label: str | None = Field(default=None, max_length=255)
    field_mapping: dict = Field(default_factory=dict)
    enabled: bool = True
    pipeline_stage: str | None = Field(default=None, min_length=1, max_length=64)


class IntegrationSubscriptionUpdate(BaseModel):
    """Partial-update shape for the mapping editor + enable/disable
    toggle in the Settings UI. `external_form_id` is immutable — to
    point at a different form, delete + recreate.

    `pipeline_stage` (Step 10): omit to leave unchanged; pass ``null``
    explicitly to clear an existing override (Pydantic v2 distinguishes
    absent-vs-null via `model_fields_set`; the service reads that)."""

    external_form_label: str | None = Field(default=None, max_length=255)
    field_mapping: dict | None = None
    enabled: bool | None = None
    pipeline_stage: str | None = Field(default=None, min_length=1, max_length=64)


class DLQLeadSummary(BaseModel):
    """Who a failed lead import is, read from the stored payload.
    Google payloads carry the submitted answers; Meta payloads carry
    ids only, so name / email / phone stay None for Meta rows."""

    name: str | None
    email: str | None
    phone: str | None
    external_lead_id: str | None
    external_form_id: str | None
    is_test: bool


class IntegrationDLQRead(ORMModel):
    """DLQ row projection. The Settings page lists these as "Failed
    lead imports" with a Retry button per row; `replayed_at` populates
    once the row has been re-enqueued (and stays populated forever so
    an Owner can see which leads have already been retried)."""

    id: uuid.UUID
    org_id: uuid.UUID
    integration_id: uuid.UUID | None
    provider: IntegrationProviderLiteral
    payload: dict
    error_message: str
    retries_attempted: int
    created_at: datetime
    replayed_at: datetime | None
    replayed_by: uuid.UUID | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def lead(self) -> DLQLeadSummary:
        """Lead identity for the table row, parsed from `payload`."""
        return DLQLeadSummary(**dlq_lead_summary(self.provider, self.payload))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reason(self) -> str:
        """Plain-language version of `error_message` for Owners."""
        return dlq_reason(self.provider, self.error_message)


IntegrationDLQListResponse = PaginatedResponse[IntegrationDLQRead]


class SubscriptionMappingUpdate(BaseModel):
    """Step-8 endpoint body: full replacement of a subscription's
    `field_mapping`. Keys are ad-platform field names (Google's
    `column_name`, Meta's form field `name`); values are CRM target
    keys validated by the router against `leads.imports.targets`.

    Using a dict (not a list of pairs) matches the JSONB column shape
    and lets the editor send one POST per save. Empty dict is allowed
    — means "drop all fields" and the worker will DLQ inbound payloads
    until the operator restores at least one mapping."""

    model_config = ConfigDict(extra="forbid")

    mapping: dict[str, str] = Field(default_factory=dict)


class ProviderDeliveryStatus(BaseModel):
    """Per-provider row inside `IntegrationStatusResponse`. Drives
    the Settings dashboard panel: green dot if recent delivery,
    amber if DLQ count > 0, none if neither connected nor delivered."""

    provider: IntegrationProviderLiteral
    status: IntegrationStatusLiteral
    last_delivery_at: datetime | None
    deliveries_24h_accepted: int
    deliveries_24h_failed: int


class IntegrationStatusResponse(BaseModel):
    """Response shape for `GET /api/v1/integrations/status`. Polled
    every ~30s by the Settings panel. Always returns ALL providers
    (even un-connected) so the panel can show "Not connected" tiles
    consistently."""

    providers: list[ProviderDeliveryStatus]
    dlq_open_total: int  # unreplayed + undiscarded rows across providers


__all__ = [
    "IntegrationDLQListResponse",
    "IntegrationDLQRead",
    "IntegrationProviderLiteral",
    "IntegrationRead",
    "IntegrationStatusLiteral",
    "IntegrationStatusResponse",
    "IntegrationSubscriptionCreate",
    "IntegrationSubscriptionRead",
    "IntegrationSubscriptionUpdate",
    "IntegrationUpsert",
    "ProviderDeliveryStatus",
    "SubscriptionMappingUpdate",
]
