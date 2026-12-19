"""Stateless MCP 2026-07-28 server for SSRA tcc (get_tcc_status T1, request_tcc T3, offline VC QR & revocation T0)."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from ssra_adapters import MockETaxAdapter
from ssra_core import McpErrorCode, RiskTier, SSRAError, juba_today, new_id
from ssra_mcp import (
    JSON_SCHEMA_2020_12,
    RegisteredTool,
    StatelessMcpServer,
    ToolAnnotations,
    ToolContext,
    require_subject_ref,
)
from ssra_security import IssuerTrustRegistry, verify_vc_qr_payload


def create_tcc_mcp_server(
    *,
    enable_t3_request_tcc: bool | None = None,
    vc_trust_registry: IssuerTrustRegistry | None = None,
) -> StatelessMcpServer:
    """Create the stateless MCP 2026-07-28 server for TCC status, T3 application, and offline W3C VC 2.0 checks."""
    t3_enabled = (
        enable_t3_request_tcc
        if enable_t3_request_tcc is not None
        else os.getenv("SSRA_ENABLE_UPSTREAM_T3_TCC") == "1"
    )
    trust_registry = vc_trust_registry if vc_trust_registry is not None else IssuerTrustRegistry()
    adapter = MockETaxAdapter()
    server = StatelessMcpServer(server_name="tcc")

    def _get_tcc_status(_args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        sub = require_subject_ref(ctx)
        rec = adapter.get_ledger_balance(subject_ref=sub)
        return {
            "tin_masked": rec.tin_masked,
            "tcc_status": rec.tcc_status,
            "tcc_expiry_date": rec.tcc_expiry_date,
            "portal_url": "https://etax.nra.gov.ss/",
            "record_id": f"etax:tcc:{sub}",
            "as_of": rec.as_of.date().isoformat(),
        }

    def _request_tcc(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        if not t3_enabled:
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "request_tcc is disabled until SSRA confirms upstream e-Tax API capability (OQ-001)",
                status_code=503,
            )
        sub = require_subject_ref(ctx)
        rec = adapter.get_ledger_balance(subject_ref=sub)
        app_id = new_id("tcc_req")
        return {
            "application_id": app_id,
            "tin_masked": rec.tin_masked,
            "purpose": str(args["purpose"]),
            "status": "SUBMITTED_ON_ETAX",
            "record_id": app_id,
            "as_of": juba_today().isoformat(),
        }

    server.register_tool(
        RegisteredTool(
            name="get_tcc_status",
            description="Retrieve the authenticated taxpayer's Tax Compliance Certificate (TCC) status from e-Tax.",
            tier=RiskTier.T1,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "properties": {},
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "tin_masked",
                    "tcc_status",
                    "tcc_expiry_date",
                    "portal_url",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "tin_masked": {"type": "string"},
                    "tcc_status": {"type": "string"},
                    "tcc_expiry_date": {"type": ["string", "null"]},
                    "portal_url": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="CONFIDENTIAL_TAXPAYER",
            upstream_system="ssra-etax-adapter",
            handler=_get_tcc_status,
        )
    )

    def _verify_offline_vc_qr(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        qr_payload = str(args["qr_payload"])
        res = verify_vc_qr_payload(qr_payload, trust_registry=trust_registry)
        degraded_mode = (
            "REFERENCE_FIXTURE"
            if res.is_reference_trust_root
            else ("OFFLINE_VERIFIED" if res.valid else "NONE")
        )
        record_id = (
            f"vc:verify:{res.credential_id}"
            if res.credential_id
            else f"vc:verify:sha256:{hashlib.sha256(qr_payload.encode('utf-8', errors='surrogatepass')).hexdigest()[:16]}"
        )
        return {
            "valid": res.valid,
            "status": res.status.value,
            "reason": res.reason,
            "credential_id": res.credential_id,
            "credential_type": res.credential_type.value if res.credential_type else None,
            "issuer": res.issuer,
            "key_id": res.key_id,
            "valid_until_juba": res.valid_until_juba,
            "is_reference_trust_root": res.is_reference_trust_root,
            "claims": dict(res.claims),
            "record_id": record_id,
            "as_of": res.verified_at.date().isoformat(),
            "_provenance": {"degraded_mode": degraded_mode},
        }

    def _get_vc_revocation_status(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        cred_id = str(args["credential_id"]).strip()
        if not cred_id:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "credential_id must not be blank",
                status_code=400,
            )
        if not trust_registry.is_configured:
            revoked = False
            status = "TRUST_ROOT_UNCONFIGURED"
            guidance = (
                "No SSRA offline verification trust root or revocation snapshot is configured "
                "(OQ-019). Verification fails closed."
            )
            degraded_mode = "NONE"
        elif trust_registry.is_revoked(cred_id):
            revoked = True
            status = "REVOKED"
            guidance = (
                "Credential ID appears in the local SSRA revocation registry. Reject presentation "
                "and escalate to SSRA Verification Desk."
            )
            degraded_mode = (
                "REFERENCE_FIXTURE"
                if trust_registry.is_reference_trust_root
                else "OFFLINE_VERIFIED"
            )
        else:
            revoked = False
            status = "NOT_REVOKED_IN_LOCAL_REGISTRY"
            guidance = (
                "Credential ID is not listed in the local revocation snapshot. Confirm the "
                "Ed25519 cryptographic signature via verify_offline_vc_qr."
            )
            degraded_mode = (
                "REFERENCE_FIXTURE"
                if trust_registry.is_reference_trust_root
                else "OFFLINE_VERIFIED"
            )
        return {
            "credential_id": cred_id,
            "revoked": revoked,
            "status": status,
            "trust_root_configured": trust_registry.is_configured,
            "is_reference_trust_root": trust_registry.is_reference_trust_root,
            "guidance": guidance,
            "record_id": f"vc:revocation:{cred_id}",
            "as_of": juba_today().isoformat(),
            "_provenance": {"degraded_mode": degraded_mode},
        }

    server.register_tool(
        RegisteredTool(
            name="request_tcc",
            description="Submit an electronic Tax Compliance Certificate (TCC) application on e-Tax (Tier T3, step-up & confirmation required).",
            tier=RiskTier.T3,
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True
            ),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["purpose"],
                "properties": {
                    "purpose": {
                        "type": "string",
                        "enum": ["TENDER", "CUSTOMS_CLEARANCE", "LICENSE_RENEWAL", "GENERAL"],
                    }
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "application_id",
                    "tin_masked",
                    "purpose",
                    "status",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "application_id": {"type": "string"},
                    "tin_masked": {"type": "string"},
                    "purpose": {"type": "string"},
                    "status": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="CONFIDENTIAL_TAXPAYER",
            upstream_system="ssra-etax-adapter",
            handler=_request_tcc,
        )
    )

    server.register_tool(
        RegisteredTool(
            name="verify_offline_vc_qr",
            description="Offline-verify a compact SSRAVC2 W3C Verifiable Credential 2.0 Ed25519 QR payload against the configured SSRA trust root (OQ-019).",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["qr_payload"],
                "properties": {
                    "qr_payload": {"type": "string", "minLength": 8, "maxLength": 4096},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "valid",
                    "status",
                    "reason",
                    "credential_id",
                    "credential_type",
                    "issuer",
                    "key_id",
                    "valid_until_juba",
                    "is_reference_trust_root",
                    "claims",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "valid": {"type": "boolean"},
                    "status": {"type": "string"},
                    "reason": {"type": "string"},
                    "credential_id": {"type": ["string", "null"]},
                    "credential_type": {"type": ["string", "null"]},
                    "issuer": {"type": ["string", "null"]},
                    "key_id": {"type": ["string", "null"]},
                    "valid_until_juba": {"type": ["string", "null"]},
                    "is_reference_trust_root": {"type": "boolean"},
                    "claims": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-vc-offline-verifier",
            handler=_verify_offline_vc_qr,
        )
    )

    server.register_tool(
        RegisteredTool(
            name="get_vc_revocation_status",
            description="Check whether an SSRA W3C Verifiable Credential ID is revoked in the local offline revocation snapshot (OQ-019).",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["credential_id"],
                "properties": {
                    "credential_id": {"type": "string", "minLength": 3, "maxLength": 256},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "credential_id",
                    "revoked",
                    "status",
                    "trust_root_configured",
                    "is_reference_trust_root",
                    "guidance",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "credential_id": {"type": "string"},
                    "revoked": {"type": "boolean"},
                    "status": {"type": "string"},
                    "trust_root_configured": {"type": "boolean"},
                    "is_reference_trust_root": {"type": "boolean"},
                    "guidance": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-vc-revocation-registry",
            handler=_get_vc_revocation_status,
        )
    )
    return server


mcp_server = create_tcc_mcp_server()
app = mcp_server.create_fastapi_app()
