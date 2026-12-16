"""Create Lead node (``tasks/chatbot-builder`` Step 10).

Hands the run's contact to the shared lead intake
(:func:`core.leads.ingest.ingest`) — the same dedup + routing every
other channel gets: a contact who already has an open lead gets a
"touchpoint" note on it instead of a second lead, and a new lead is
round-robined to someone with ``leads.own``. The lead's source is
always ``chatbot``; the step's free-text ``source`` label is kept on
the lead's attribution so reports can still tell bots apart.

Config shape::

    {
      "source": "chatbot",                   # label saved on the lead's attribution
      "budget_from": "answers.budget",       # optional path resolution
      "expected_close_date_from": "answers.close_date",
      "pipeline_stage": null,                # None → default first stage
      "custom_field_map": {                  # optional answers → lead.custom_data
        "industry": "answers.industry",
        "notes": "answers.notes"
      }
    }

Output ports: ``created`` (default) — a new lead, or the contact's open
lead reused (``output.merged``); ``error`` — the intake rejected the
payload. Either way the run remembers the lead, so later steps that
save answers onto the lead write to it.
"""

from __future__ import annotations

from typing import Any

from src.app.core.chatbots.engine import (
    NodeExecutionContext,
    NodeResult,
    register_node,
)

_NODE_TYPE = "create_lead"


async def handle(ctx: NodeExecutionContext) -> NodeResult:
    cfg = ctx.node_config or {}
    label = str(cfg.get("source") or "chatbot")

    if ctx.run.contact_id is None:
        return NodeResult(
            skip_reason="no_contact_on_run",
            output={"reason": "create_lead needs a contact_id on the run"},
        )

    if ctx.is_test:
        return NodeResult(
            next_edge_label="created",
            output={
                "source": "chatbot",
                "label": label,
                "contact_id": str(ctx.run.contact_id),
                "test_mode": True,
            },
        )

    # Resolve config paths against the run's answers scope.
    def _from_path(path: str | None) -> Any:
        if not path:
            return None
        if not path.startswith("answers."):
            return path  # literal value
        key = path.split(".", 1)[1]
        return ((ctx.run_context or {}).get("answers") or {}).get(key)

    budget = _from_path(cfg.get("budget_from"))
    expected_close = _from_path(cfg.get("expected_close_date_from"))

    custom_data: dict[str, Any] = {}
    for field_key, path in (cfg.get("custom_field_map") or {}).items():
        value = _from_path(path)
        if value is not None:
            custom_data[str(field_key)] = value

    try:
        from src.app.core.leads.ingest import ingest
        from src.app.core.leads.models import LeadSource
        from src.app.core.leads.schemas import LeadCreate

        payload = LeadCreate(
            contact_id=ctx.run.contact_id,
            pipeline_stage=cfg.get("pipeline_stage"),
            source=LeadSource.chatbot,
            budget=budget,
            expected_close_date=expected_close,
            custom_data=custom_data,
            attribution={
                "chatbot_id": str(ctx.run.chatbot_id),
                "chatbot_run_id": str(ctx.run.id),
                "label": label,
            },
        )
        # No signed-in user: a new lead is round-robined, and a contact
        # at the tag cap never loses the lead.
        result = await ingest(
            ctx.session,
            org_id=ctx.run.org_id,
            source=LeadSource.chatbot,
            contact_id=ctx.run.contact_id,
            lead_payload=payload,
            strict_tags=False,
        )
    except Exception as exc:  # noqa: BLE001
        return NodeResult(
            next_edge_label="error",
            skip_reason="lead_service_rejected",
            output={"error": str(exc), "source": "chatbot", "label": label},
        )

    ctx.run.lead_id = result.lead_id
    return NodeResult(
        next_edge_label="created",
        output={
            "lead_id": str(result.lead_id),
            "contact_id": str(ctx.run.contact_id),
            "source": "chatbot",
            "label": label,
            "merged": result.action == "merged",
        },
    )


register_node(_NODE_TYPE, handle)
