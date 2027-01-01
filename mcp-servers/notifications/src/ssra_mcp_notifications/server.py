"""Stateless MCP 2026-07-28 server for SSRA notifications (Tier T2, consent-checked)."""

from __future__ import annotations

from typing import Any

from ssra_adapters import MockNotificationConsentAdapter, NotificationConsentPort
from ssra_core import AuthLevel, McpErrorCode, RiskTier, SSRAError, juba_today, new_id
from ssra_mcp import (
    JSON_SCHEMA_2020_12,
    RegisteredTool,
    StatelessMcpServer,
    ToolAnnotations,
    ToolContext,
    require_subject_ref,
)

_ALLOWED_NOTIFICATION_WORKLOADS: frozenset[str] = frozenset(
    {"ssra-agent-runtime", "ssra-console-staff", "ssra-system-scheduler"}
)
# Each approved template, and the purpose for which the taxpayer must have agreed to get it.
_TEMPLATE_PURPOSES: dict[str, str] = {"ssra_filing_reminder_v1": "FILING_REMINDERS"}


def create_notifications_mcp_server(
    consents: NotificationConsentPort | None = None,
) -> StatelessMcpServer:
    server = StatelessMcpServer(server_name="notifications")
    consent_record = consents if consents is not None else MockNotificationConsentAdapter()

    def _send_template(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        subject_ref = require_subject_ref(ctx)
        if (
            ctx.claims.act.sub not in _ALLOWED_NOTIFICATION_WORKLOADS
            and ctx.claims.auth_level != AuthLevel.STAFF_PASSKEY
        ):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "send_template_message is restricted to authorized SSRA staff or system workloads (Section 8.4)",
                status_code=403,
            )
        if not consent_record.has_consent(
            subject_ref=subject_ref,
            channel=args["channel"],
            purpose=_TEMPLATE_PURPOSES[args["template_id"]],
        ):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Hard Non-Goal: No outbound messages without verified opt-in consent",
                status_code=403,
            )
        msg_id = new_id("ntf")
        return {
            "notification_id": msg_id,
            "template_id": args["template_id"],
            "status": "QUEUED_WITH_VERIFICATION_FOOTER",
            "record_id": msg_id,
            "as_of": juba_today().isoformat(),
        }

    server.register_tool(
        RegisteredTool(
            name="send_template_message",
            description="Send an approved SSRA notification template to a taxpayer who agreed to get it on this channel (staff or system only).",
            tier=RiskTier.T2,
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True
            ),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["template_id", "channel"],
                "properties": {
                    "template_id": {"type": "string", "enum": sorted(_TEMPLATE_PURPOSES)},
                    "channel": {"type": "string", "enum": ["sms", "whatsapp"]},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "notification_id",
                    "template_id",
                    "status",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "notification_id": {"type": "string"},
                    "template_id": {"type": "string"},
                    "status": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="CONFIDENTIAL_TAXPAYER",
            upstream_system="ssra-channel-gateway",
            handler=_send_template,
        )
    )
    return server


mcp_server = create_notifications_mcp_server()
app = mcp_server.create_fastapi_app()
