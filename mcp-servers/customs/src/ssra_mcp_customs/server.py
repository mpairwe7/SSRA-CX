"""Stateless MCP 2026-07-28 server for SSRA customs (tariff, duties, declarations, Nimule E-Permit & MoFP LNO — OQ-002/OQ-023)."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from ssra_adapters import MockEBorderAndExemptionAdapter, MockECustomsAdapter
from ssra_core import McpErrorCode, RiskTier, SSRAError
from ssra_mcp import (
    JSON_SCHEMA_2020_12,
    RegisteredTool,
    StatelessMcpServer,
    ToolAnnotations,
    ToolContext,
    require_subject_ref,
)

MAX_CIF_VALUE_USD = Decimal("1000000000")
_GROUPED_CIF_RE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d{1,6})?$")
_PLAIN_CIF_RE = re.compile(r"^\d+(?:\.\d{1,6})?$")


def create_customs_mcp_server() -> StatelessMcpServer:
    """Create the stateless MCP 2026-07-28 server for SSRA customs tariffs, duties, declarations, E-Permits, and MoFP LNOs."""
    adapter = MockECustomsAdapter()
    eborder_adapter = MockEBorderAndExemptionAdapter()
    server = StatelessMcpServer(server_name="customs")

    def _lookup_tariff(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        """Look up customs tariff and official BoSS FX rate for an HS code."""
        t = adapter.lookup_tariff(str(args["hs_code"]))
        return {
            "hs_code": t.hs_code,
            "description": t.description,
            "duty_rate_percent": t.duty_rate_percent,
            "excise_rate_percent": t.excise_rate_percent,
            "legal_ref": t.legal_ref,
            "boss_official_fx_rate_ssp_per_usd": t.boss_official_fx_rate_ssp_per_usd,
            "record_id": f"ecustoms:tariff:{t.hs_code}",
            "as_of": t.as_of.date().isoformat(),
            "_provenance": {
                "degraded_mode": "REFERENCE_FIXTURE" if t.is_reference_fixture else "NONE"
            },
        }

    def _estimate_duties(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        """Estimate customs duty in SSP using the official BoSS FX rate and finite Decimal bounds."""
        # Principle 2 & Section 2: Foreign-currency customs values convert to SSP strictly at the
        # official Bank of South Sudan (BoSS) rate from the adapter—never guessed by the LLM.
        t = adapter.lookup_tariff(str(args["hs_code"]))
        raw_cif = args["cif_value_usd"]
        stripped_cif = str(raw_cif).strip()
        cleaned_cif = stripped_cif.replace(",", "")
        bad_cif_input = (
            isinstance(raw_cif, bool)
            or ("," in stripped_cif and not _GROUPED_CIF_RE.match(stripped_cif))
            or not _PLAIN_CIF_RE.match(cleaned_cif)
            or len(cleaned_cif) > 32
        )
        if bad_cif_input:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "cif_value_usd must be a valid decimal number",
                status_code=400,
            )
        cif_usd = Decimal(cleaned_cif)
        if not cif_usd.is_finite() or cif_usd < Decimal("0") or cif_usd > MAX_CIF_VALUE_USD:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                f"cif_value_usd must be a finite number between 0 and {MAX_CIF_VALUE_USD}",
                status_code=400,
            )
        fx = Decimal(t.boss_official_fx_rate_ssp_per_usd)
        cif_ssp = (cif_usd * fx).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        duty_rate = Decimal(t.duty_rate_percent)
        duty_ssp = (cif_ssp * duty_rate / Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
        return {
            "hs_code": t.hs_code,
            "cif_value_usd": str(cif_usd),
            "boss_official_fx_rate_ssp_per_usd": str(fx),
            "customs_value_ssp": str(cif_ssp),
            "duty_rate_percent": str(duty_rate),
            "estimated_duty_ssp": str(duty_ssp),
            "is_estimate": True,
            "disclaimer": (
                "ESTIMATE ONLY. Sample tariff and exchange rate, not official rates (OQ-002). "
                "Ask an SSRA customs officer for the official figures."
                if t.is_reference_fixture
                else "ESTIMATE ONLY. Final assessment is issued by SSRA Customs."
            ),
            "record_id": f"ecustoms:estimate:{t.hs_code}:{cif_usd}",
            "as_of": t.as_of.date().isoformat(),
            "_provenance": {
                "degraded_mode": "REFERENCE_FIXTURE" if t.is_reference_fixture else "NONE"
            },
        }

    def _get_declaration_status(_args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        """Retrieve the authenticated importer's masked customs declaration status."""
        sub = require_subject_ref(ctx)
        dec = adapter.get_declaration_status(subject_ref=sub)
        return {
            "declaration_ref_masked": dec.declaration_ref_masked,
            "port_of_entry": dec.port_of_entry,
            "status": dec.status,
            "assessed_duty_ssp": dec.assessed_duty_ssp,
            "boss_official_fx_rate_used": dec.boss_official_fx_rate_used,
            "record_id": f"ecustoms:dec:{sub}",
            "as_of": dec.as_of.date().isoformat(),
        }

    server.register_tool(
        RegisteredTool(
            name="lookup_tariff",
            description="Look up published SSRA customs tariff rates and official Bank of South Sudan FX rate by HS code.",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["hs_code"],
                "properties": {"hs_code": {"type": "string", "minLength": 4}},
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "hs_code",
                    "description",
                    "duty_rate_percent",
                    "excise_rate_percent",
                    "legal_ref",
                    "boss_official_fx_rate_ssp_per_usd",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "hs_code": {"type": "string"},
                    "description": {"type": "string"},
                    "duty_rate_percent": {"type": "string"},
                    "excise_rate_percent": {"type": "string"},
                    "legal_ref": {"type": "string"},
                    "boss_official_fx_rate_ssp_per_usd": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-ecustoms-adapter",
            handler=_lookup_tariff,
        )
    )

    server.register_tool(
        RegisteredTool(
            name="estimate_duties",
            description="Deterministically estimate customs duties in SSP using the official Bank of South Sudan (BoSS) FX rate.",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["hs_code", "cif_value_usd"],
                "properties": {
                    "hs_code": {"type": "string", "minLength": 4},
                    "cif_value_usd": {"type": ["string", "number"]},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "hs_code",
                    "cif_value_usd",
                    "boss_official_fx_rate_ssp_per_usd",
                    "customs_value_ssp",
                    "duty_rate_percent",
                    "estimated_duty_ssp",
                    "is_estimate",
                    "disclaimer",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "hs_code": {"type": "string"},
                    "cif_value_usd": {"type": "string"},
                    "boss_official_fx_rate_ssp_per_usd": {"type": "string"},
                    "customs_value_ssp": {"type": "string"},
                    "duty_rate_percent": {"type": "string"},
                    "estimated_duty_ssp": {"type": "string"},
                    "is_estimate": {"type": "boolean", "const": True},
                    "disclaimer": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-ecustoms-adapter",
            handler=_estimate_duties,
        )
    )

    def _verify_epermit(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        """Verify a Nimule/border electronic clearance E-Permit (OQ-023; fails closed in production)."""
        rec = eborder_adapter.verify_epermit(permit_ref=str(args["permit_ref"]))
        return {
            "permit_ref": rec.permit_ref,
            "port_of_entry": rec.port_of_entry,
            "status": rec.status,
            "issued_for_tin_masked": rec.issued_for_tin_masked,
            "is_free_of_charge": rec.is_free_of_charge,
            "is_reference_fixture": rec.is_reference_fixture,
            "guidance": rec.guidance,
            "record_id": f"eborder:epermit:{rec.permit_ref}",
            "as_of": rec.as_of.date().isoformat(),
            "_provenance": {
                "degraded_mode": "REFERENCE_FIXTURE" if rec.is_reference_fixture else "NONE"
            },
        }

    def _verify_exemption_no_objection(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        """Verify a Ministry of Finance and Planning exemption certificate and SSRA 3-month Letter of No Objection (OQ-023)."""
        rec = eborder_adapter.verify_exemption_no_objection(
            mofp_certificate_ref=str(args["mofp_certificate_ref"])
        )
        return {
            "mofp_certificate_ref": rec.mofp_certificate_ref,
            "issuing_authority": rec.issuing_authority,
            "letter_of_no_objection_ref": rec.letter_of_no_objection_ref,
            "status": rec.status,
            "valid_from": rec.valid_from.isoformat() if rec.valid_from else None,
            "valid_until": rec.valid_until.isoformat() if rec.valid_until else None,
            "validity_days": rec.validity_days,
            "is_reference_fixture": rec.is_reference_fixture,
            "guidance": rec.guidance,
            "record_id": f"mofp:lno:{rec.mofp_certificate_ref}",
            "as_of": rec.as_of.date().isoformat(),
            "_provenance": {
                "degraded_mode": "REFERENCE_FIXTURE" if rec.is_reference_fixture else "NONE"
            },
        }

    server.register_tool(
        RegisteredTool(
            name="get_declaration_status",
            description="Retrieve the authenticated importer's customs declaration status (OQ-002 mock adapter).",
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
                    "declaration_ref_masked",
                    "port_of_entry",
                    "status",
                    "assessed_duty_ssp",
                    "boss_official_fx_rate_used",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "declaration_ref_masked": {"type": "string"},
                    "port_of_entry": {"type": "string"},
                    "status": {"type": "string"},
                    "assessed_duty_ssp": {"type": "string"},
                    "boss_official_fx_rate_used": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="CONFIDENTIAL_TAXPAYER",
            upstream_system="ssra-ecustoms-adapter",
            handler=_get_declaration_status,
        )
    )

    server.register_tool(
        RegisteredTool(
            name="verify_epermit",
            description="Verify a Nimule or border station electronic E-Permit clearance reference (OQ-023; fails closed in production).",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["permit_ref"],
                "properties": {
                    "permit_ref": {"type": "string", "minLength": 4, "maxLength": 64},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "permit_ref",
                    "port_of_entry",
                    "status",
                    "issued_for_tin_masked",
                    "is_free_of_charge",
                    "is_reference_fixture",
                    "guidance",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "permit_ref": {"type": "string"},
                    "port_of_entry": {"type": "string"},
                    "status": {"type": "string"},
                    "issued_for_tin_masked": {"type": ["string", "null"]},
                    "is_free_of_charge": {"type": "boolean", "const": True},
                    "is_reference_fixture": {"type": "boolean"},
                    "guidance": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-epermit-mofp-adapter",
            handler=_verify_epermit,
        )
    )

    server.register_tool(
        RegisteredTool(
            name="verify_exemption_no_objection",
            description="Verify a Ministry of Finance and Planning (MoFP) tax exemption certificate and its SSRA 3-month Letter of No Objection (OQ-023).",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["mofp_certificate_ref"],
                "properties": {
                    "mofp_certificate_ref": {"type": "string", "minLength": 4, "maxLength": 64},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "mofp_certificate_ref",
                    "issuing_authority",
                    "letter_of_no_objection_ref",
                    "status",
                    "valid_from",
                    "valid_until",
                    "validity_days",
                    "is_reference_fixture",
                    "guidance",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "mofp_certificate_ref": {"type": "string"},
                    "issuing_authority": {"type": "string"},
                    "letter_of_no_objection_ref": {"type": ["string", "null"]},
                    "status": {"type": "string"},
                    "valid_from": {"type": ["string", "null"]},
                    "valid_until": {"type": ["string", "null"]},
                    "validity_days": {"type": "integer"},
                    "is_reference_fixture": {"type": "boolean"},
                    "guidance": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-epermit-mofp-adapter",
            handler=_verify_exemption_no_objection,
        )
    )
    return server


mcp_server = create_customs_mcp_server()
app = mcp_server.create_fastapi_app()
