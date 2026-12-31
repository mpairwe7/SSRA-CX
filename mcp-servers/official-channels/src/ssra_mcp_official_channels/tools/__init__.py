"""Tools for ssra_mcp_official_channels (verify_payment_account, verify_sender, report_scam, report_illegal_checkpoint)."""

from __future__ import annotations

from typing import Any

from ssra_adapters import MockOfficialChannelsAdapter
from ssra_core import McpErrorCode, RiskTier, SSRAError, juba_today, new_id
from ssra_core.deployment import is_reference_mode
from ssra_mcp import (
    JSON_SCHEMA_2020_12,
    RegisteredTool,
    ToolAnnotations,
    ToolContext,
    require_subject_ref,
)


def build_official_channels_tools(adapter: MockOfficialChannelsAdapter) -> list[RegisteredTool]:
    def _verify_payment_account(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        entry = adapter.verify_identifier(str(args["account_or_portal"]))
        return {
            "identifier": entry.identifier,
            "status": entry.status,
            "guidance": entry.guidance,
            "record_id": f"official_channel:{entry.identifier}",
            "as_of": juba_today().isoformat(),
        }

    def _verify_sender(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        entry = adapter.verify_identifier(str(args["sender_id_or_url"]))
        return {
            "identifier": entry.identifier,
            "status": entry.status,
            "guidance": entry.guidance,
            "record_id": f"official_sender:{entry.identifier}",
            "as_of": juba_today().isoformat(),
        }

    def _report_scam(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        report_id = new_id("scam")
        return {
            "report_id": report_id,
            "status": "RECORDED_NOT_FORWARDED",
            "suspected_identifier": str(args["suspected_identifier"]),
            "record_id": report_id,
            "as_of": juba_today().isoformat(),
        }

    def _report_illegal_checkpoint(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        sub = require_subject_ref(ctx)
        if not is_reference_mode():
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "report_illegal_checkpoint is unavailable in production until SSRA approves the live SecOps and Internal Affairs intake API (OQ-010/OQ-024).",
                status_code=503,
            )
        location_detail = str(args["location_detail"]).strip()
        if len(location_detail) < 3:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "location_detail must contain at least 3 non-whitespace characters",
                status_code=400,
            )
        intake_id = new_id("chkpt")
        return {
            "intake_id": intake_id,
            "status": "REFERENCE_RECORD_NOT_FORWARDED",
            "corridor": str(args["corridor"]),
            "location_detail": location_detail,
            "is_reference_fixture": True,
            "guidance": (
                "This record exists only in this reference system: SSRA has not received it. "
                "Under Presidential Order No. 35/2025, unauthorized roadblock or cash tax "
                "collection is strictly prohibited; escalate live incidents to SSRA SecOps & "
                "Internal Affairs."
            ),
            "record_id": f"checkpoint:{sub}:{intake_id}",
            "as_of": juba_today().isoformat(),
            "_provenance": {"degraded_mode": "REFERENCE_FIXTURE"},
        }

    return [
        RegisteredTool(
            name="verify_payment_account",
            description="Verify whether a payment portal or bank collection path is an official SSRA channel under the March 2026 cash-free directive.",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["account_or_portal"],
                "properties": {
                    "account_or_portal": {"type": "string", "minLength": 2},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["identifier", "status", "guidance", "record_id", "as_of"],
                "properties": {
                    "identifier": {"type": "string"},
                    "status": {"type": "string"},
                    "guidance": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-official-channels-registry",
            handler=_verify_payment_account,
        ),
        RegisteredTool(
            name="verify_sender",
            description="Verify whether an SMS sender ID, WhatsApp number, or website domain belongs to SSRA.",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["sender_id_or_url"],
                "properties": {
                    "sender_id_or_url": {"type": "string", "minLength": 2},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["identifier", "status", "guidance", "record_id", "as_of"],
                "properties": {
                    "identifier": {"type": "string"},
                    "status": {"type": "string"},
                    "guidance": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-official-channels-registry",
            handler=_verify_sender,
        ),
        RegisteredTool(
            name="report_scam",
            description="Submit an impersonation or fake tax collector scam report to SSRA Compliance & SecOps.",
            tier=RiskTier.T2,
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True
            ),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["suspected_identifier", "summary"],
                "properties": {
                    "suspected_identifier": {"type": "string", "minLength": 2},
                    "summary": {"type": "string", "minLength": 5, "maxLength": 1000},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "report_id",
                    "status",
                    "suspected_identifier",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "report_id": {"type": "string"},
                    "status": {"type": "string"},
                    "suspected_identifier": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="CONFIDENTIAL_TAXPAYER",
            upstream_system="ssra-case-service",
            handler=_report_scam,
        ),
        RegisteredTool(
            name="report_illegal_checkpoint",
            description="Submit a confirmed report of an illegal roadblock, unauthorized state tax checkpoint, or prohibited cash demand to SSRA SecOps & Internal Affairs (Tier T2, OQ-010/OQ-024).",
            tier=RiskTier.T2,
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True
            ),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["corridor", "location_detail", "summary"],
                "properties": {
                    "corridor": {
                        "type": "string",
                        "enum": ["JUBA_NIMULE", "JUBA_KAYA", "STATE_TAX_DISPUTE", "OTHER"],
                    },
                    "location_detail": {"type": "string", "minLength": 3, "maxLength": 200},
                    "summary": {"type": "string", "minLength": 5, "maxLength": 1000},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "intake_id",
                    "status",
                    "corridor",
                    "location_detail",
                    "is_reference_fixture",
                    "guidance",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "intake_id": {"type": "string"},
                    "status": {"type": "string"},
                    "corridor": {"type": "string"},
                    "location_detail": {"type": "string"},
                    "is_reference_fixture": {"type": "boolean"},
                    "guidance": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="CONFIDENTIAL_TAXPAYER",
            upstream_system="ssra-case-service",
            handler=_report_illegal_checkpoint,
        ),
    ]
