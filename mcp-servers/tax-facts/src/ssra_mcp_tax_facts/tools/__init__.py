"""Tool schemas and handlers for ssra_mcp_tax_facts."""

from __future__ import annotations

from datetime import date
from typing import Any

from ssra_adapters import B2BEInvoiceValidationRequest, MockTaxAdmin30Adapter
from ssra_core import RiskTier, TaxFactContract, juba_today
from ssra_mcp import (
    JSON_SCHEMA_2020_12,
    RegisteredTool,
    ToolAnnotations,
    ToolContext,
    require_subject_ref,
)
from ssra_rules import TaxFactsRegistry

_FACT_KEY_SCHEMA = {"type": "string", "minLength": 2}


def _provenance_of(fact: TaxFactContract) -> dict[str, str]:
    return {
        "record_id": f"tax_fact:{fact.key}:{fact.version}",
        "as_of": fact.effective_from.isoformat(),
    }


def build_tax_facts_tools(registry: TaxFactsRegistry) -> list[RegisteredTool]:
    ta30_adapter = MockTaxAdmin30Adapter()

    def _get_tax_fact(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        as_of_str = args.get("as_of")
        as_of_date = date.fromisoformat(str(as_of_str)) if as_of_str else juba_today()
        fact = registry.get_fact(str(args["key"]), as_of=as_of_date)
        return {"fact": fact.model_dump(mode="json"), **_provenance_of(fact)}

    def _list_tax_facts(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        keys = args.get("keys")
        prefix = args.get("prefix")
        today = juba_today()
        if keys:
            # A key without an approved fact fails the whole call, so that no caller can miss it.
            facts = [registry.get_fact(str(key), as_of=today) for key in keys]
        else:
            facts = registry.list_facts(prefix=str(prefix) if prefix else None, as_of=today)
        return {
            "snapshot_version": registry.snapshot_version,
            "facts": [{**f.model_dump(mode="json"), **_provenance_of(f)} for f in facts],
            "record_id": f"tax_facts:{registry.snapshot_version}",
            "as_of": today.isoformat(),
        }

    def _calculate_paye(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        res = registry.calculate_paye_estimate(
            str(args["gross_monthly_ssp"]),
            as_of=juba_today(),
        )
        payload = res.model_dump(mode="json")
        payload["record_id"] = f"calc:paye:{res.gross_monthly_ssp}:{res.snapshot_version}"
        return payload

    def _calculate_withholding(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        category = str(args.get("category", "goods_and_services"))
        res = registry.calculate_withholding_estimate(
            str(args["gross_amount_ssp"]),
            category=category,  # type: ignore[arg-type]
            as_of=juba_today(),
        )
        payload = res.model_dump(mode="json")
        payload["record_id"] = f"calc:wht:{category}:{res.gross_amount_ssp}:{res.snapshot_version}"
        return payload

    def _validate_b2b_einvoice(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        req = B2BEInvoiceValidationRequest.model_validate(args)
        res = ta30_adapter.validate_b2b_einvoice(req)
        return {
            "invoice_id": res.invoice_id,
            "valid": res.valid,
            "syntax_ok": res.syntax_ok,
            "arithmetic_ok": res.arithmetic_ok,
            "exemption_ref_ok": res.exemption_ref_ok,
            "issues": list(res.issues),
            "computed_total": res.computed_total,
            "standard": res.standard,
            "record_id": f"ta30:einvoice:{res.invoice_id}",
            "as_of": res.as_of.date().isoformat(),
            "_provenance": {"degraded_mode": "OFFLINE_VERIFIED"},
        }

    def _get_eaudit_case_status(_args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        sub = require_subject_ref(ctx)
        rec = ta30_adapter.get_eaudit_case_status(subject_ref=sub)
        return {
            "case_ref_masked": rec.case_ref_masked,
            "module": rec.module,
            "stage": rec.stage,
            "outstanding_notice_count": rec.outstanding_notice_count,
            "is_reference_fixture": rec.is_reference_fixture,
            "guidance": rec.guidance,
            "record_id": f"ta30:eaudit:{sub}",
            "as_of": rec.as_of.date().isoformat(),
            "_provenance": {
                "degraded_mode": "REFERENCE_FIXTURE" if rec.is_reference_fixture else "NONE"
            },
        }

    return [
        RegisteredTool(
            name="get_tax_fact",
            description="Retrieve an exact versioned SSRA TaxFact (rate, threshold, deadline, or fee) with its statutory citation.",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["key"],
                "properties": {
                    "key": _FACT_KEY_SCHEMA,
                    "as_of": {"type": "string", "format": "date"},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["fact", "record_id", "as_of"],
                "properties": {
                    "fact": {"type": "object"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-rules-engine",
            handler=_get_tax_fact,
        ),
        RegisteredTool(
            name="list_tax_facts",
            description="List active SSRA TaxFact records, each with its statutory citation: the facts with the given keys in that order, or all facts with an optional key prefix.",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "keys": {
                        "type": "array",
                        "items": _FACT_KEY_SCHEMA,
                        "minItems": 1,
                        "maxItems": 25,
                        "uniqueItems": True,
                    },
                    "prefix": {"type": "string"},
                },
                "not": {"required": ["keys", "prefix"]},
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["snapshot_version", "facts", "record_id", "as_of"],
                "properties": {
                    "snapshot_version": {"type": "string"},
                    "facts": {"type": "array"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-rules-engine",
            handler=_list_tax_facts,
        ),
        RegisteredTool(
            name="calculate_paye_estimate",
            description="Deterministically calculate a monthly Personal Income Tax (PAYE) estimate in SSP from published Tax Facts.",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["gross_monthly_ssp"],
                "properties": {
                    "gross_monthly_ssp": {
                        "type": ["string", "number"],
                        "description": "Gross monthly salary in SSP",
                    },
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "gross_monthly_ssp",
                    "estimated_tax_ssp",
                    "net_monthly_ssp",
                    "effective_rate_percent",
                    "filing_deadline_day",
                    "currency",
                    "snapshot_version",
                    "legal_ref",
                    "bands",
                    "is_estimate",
                    "disclaimer",
                    "numeric_claims",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "gross_monthly_ssp": {"type": "string"},
                    "estimated_tax_ssp": {"type": "string"},
                    "net_monthly_ssp": {"type": "string"},
                    "effective_rate_percent": {"type": "string"},
                    "filing_deadline_day": {"type": "integer"},
                    "currency": {"type": "string", "const": "SSP"},
                    "snapshot_version": {"type": "string"},
                    "legal_ref": {"type": "string"},
                    "bands": {"type": "array"},
                    "is_estimate": {"type": "boolean", "const": True},
                    "disclaimer": {"type": "string"},
                    "numeric_claims": {"type": "array"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-rules-engine",
            handler=_calculate_paye,
        ),
        RegisteredTool(
            name="calculate_withholding_estimate",
            description="Deterministically calculate a Withholding Tax (WHT) estimate in SSP from published Tax Facts.",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": ["gross_amount_ssp"],
                "properties": {
                    "gross_amount_ssp": {"type": ["string", "number"]},
                    "category": {
                        "type": "string",
                        "enum": [
                            "goods_and_services",
                            "rent",
                            "technical_fees",
                            "government_contractors_resident",
                            "government_contractors_non_resident",
                            "mobile_money_commissions",
                            "end_of_service_benefits",
                        ],
                    },
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "category",
                    "gross_amount_ssp",
                    "rate_percent",
                    "withholding_tax_ssp",
                    "net_payable_ssp",
                    "currency",
                    "snapshot_version",
                    "legal_ref",
                    "rate_fact_key",
                    "is_estimate",
                    "disclaimer",
                    "numeric_claims",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "category": {"type": "string"},
                    "gross_amount_ssp": {"type": "string"},
                    "rate_percent": {"type": "string"},
                    "withholding_tax_ssp": {"type": "string"},
                    "net_payable_ssp": {"type": "string"},
                    "currency": {"type": "string", "const": "SSP"},
                    "snapshot_version": {"type": "string"},
                    "legal_ref": {"type": "string"},
                    "rate_fact_key": {"type": "string"},
                    "is_estimate": {"type": "boolean", "const": True},
                    "disclaimer": {"type": "string"},
                    "numeric_claims": {"type": "array"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-rules-engine",
            handler=_calculate_withholding,
        ),
        RegisteredTool(
            name="validate_b2b_einvoice",
            description="Deterministically pre-validate an OECD Tax Administration 3.0 B2B e-Invoice payload for finite Decimal arithmetic and MoFP Letter of No Objection linkage (OQ-025).",
            tier=RiskTier.T0,
            annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
            input_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "invoice_id",
                    "supplier_tin_masked",
                    "buyer_tin_masked",
                    "currency",
                    "subtotal_amount",
                    "tax_amount",
                    "total_amount",
                    "tax_treatment",
                ],
                "properties": {
                    "invoice_id": {"type": "string", "minLength": 2, "maxLength": 128},
                    "supplier_tin_masked": {"type": "string", "minLength": 4, "maxLength": 32},
                    "buyer_tin_masked": {"type": "string", "minLength": 4, "maxLength": 32},
                    "currency": {"type": "string", "enum": ["SSP", "USD"]},
                    "subtotal_amount": {"type": "string", "minLength": 1, "maxLength": 64},
                    "tax_amount": {"type": "string", "minLength": 1, "maxLength": 64},
                    "total_amount": {"type": "string", "minLength": 1, "maxLength": 64},
                    "tax_treatment": {
                        "type": "string",
                        "enum": ["STANDARD", "EXEMPT_WITH_LNO", "ZERO_RATED"],
                    },
                    "exemption_lno_ref": {"type": ["string", "null"], "maxLength": 128},
                },
            },
            output_schema={
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "invoice_id",
                    "valid",
                    "syntax_ok",
                    "arithmetic_ok",
                    "exemption_ref_ok",
                    "issues",
                    "computed_total",
                    "standard",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "invoice_id": {"type": "string"},
                    "valid": {"type": "boolean"},
                    "syntax_ok": {"type": "boolean"},
                    "arithmetic_ok": {"type": "boolean"},
                    "exemption_ref_ok": {"type": "boolean"},
                    "issues": {"type": "array", "items": {"type": "string"}},
                    "computed_total": {"type": ["string", "null"]},
                    "standard": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="PUBLIC",
            upstream_system="ssra-tax-admin-30-validator",
            handler=_validate_b2b_einvoice,
        ),
        RegisteredTool(
            name="get_eaudit_case_status",
            description="Retrieve the authenticated taxpayer's masked SSRA Electronic Tax Audit case status (OQ-025; fails closed in production).",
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
                    "case_ref_masked",
                    "module",
                    "stage",
                    "outstanding_notice_count",
                    "is_reference_fixture",
                    "guidance",
                    "record_id",
                    "as_of",
                ],
                "properties": {
                    "case_ref_masked": {"type": "string"},
                    "module": {"type": "string"},
                    "stage": {"type": "string"},
                    "outstanding_notice_count": {"type": "integer"},
                    "is_reference_fixture": {"type": "boolean"},
                    "guidance": {"type": "string"},
                    "record_id": {"type": "string"},
                    "as_of": {"type": "string"},
                },
            },
            data_classification="CONFIDENTIAL_TAXPAYER",
            upstream_system="ssra-tax-admin-30-adapter",
            handler=_get_eaudit_case_status,
        ),
    ]
