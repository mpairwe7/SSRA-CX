"""Phase 4 + FDE Field-Officer Assist Mode (`services/agent-runtime/src/ssra_runtime/field_officer.py` — Section 3, 12.3 & ADR-037).

Enables authenticated SSRA domestic-tax and border customs officers (`AuthLevel.STAFF_PASSKEY`)
to run cited tariff lookups, offline W3C VC 2.0 QR verification (TCC/E-Permit/Letter of No
Objection/Receipt), Nimule E-Permit & MoFP 3-month exemption checks, BoSS TSA bank receipt
reconciliation, and on-the-spot compliance checklists with strict staff RBAC and WORM auditing.
"""

from __future__ import annotations

import hashlib

from pydantic import BaseModel, ConfigDict, Field
from ssra_adapters import (
    BankPaymentReconciliationPort,
    EBorderAndExemptionPort,
    MockBankPaymentReconciliationAdapter,
    MockEBorderAndExemptionAdapter,
)
from ssra_core import (
    AuthLevel,
    IntentName,
    LocaleCode,
    McpErrorCode,
    RequestModel,
    SSRAError,
)
from ssra_security import (
    HashChainedAuditLedger,
    IssuerTrustRegistry,
    PlannedCall,
    verify_vc_qr_payload,
)

from ssra_runtime.arguments import Argument, from_person, sources_of, values_of
from ssra_runtime.schemas import ToolArtifact
from ssra_runtime.tools import GovernedMcpGatewayClient


class FieldOfficerAssistRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    officer_id: str = Field(min_length=3)
    office_code: str = "NIMULE_CUSTOMS"
    task_type: str  # TARIFF_CHECK | VERIFY_CHANNEL | PAYE_CHECKLIST | COMPLIANCE_CHECKLIST | VERIFY_OFFLINE_VC | CHECK_EPERMIT | CHECK_EXEMPTION_NO_OBJECTION | RECONCILE_BANK_RECEIPT
    hs_code: str | None = None
    cif_value_usd: str | None = None
    candidate_channel: str | None = None
    vc_qr_payload: str | None = None
    epermit_ref: str | None = None
    mofp_certificate_ref: str | None = None
    payment_receipt_ref: str | None = None
    locale: LocaleCode = LocaleCode.EN


class FieldOfficerAssistResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    officer_id: str
    office_code: str
    task_type: str
    cited_guidance: str
    legal_ref: str
    official_portal: str = "https://etax.nra.gov.ss/"
    audit_event_hash: str


_ALLOWED_FIELD_OFFICER_TASKS = frozenset(
    {
        "TARIFF_CHECK",
        "VERIFY_CHANNEL",
        "PAYE_CHECKLIST",
        "COMPLIANCE_CHECKLIST",
        "VERIFY_OFFLINE_VC",
        "CHECK_EPERMIT",
        "CHECK_EXEMPTION_NO_OBJECTION",
        "RECONCILE_BANK_RECEIPT",
    }
)


def _required(value: str | None, field: str) -> str:
    if value is None or not value.strip():
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"This Field-Officer task needs '{field}'",
            status_code=400,
        )
    return value.strip()


def _ask_a_public_tool(
    gateway: GovernedMcpGatewayClient,
    tool: str,
    arguments: dict[str, Argument],
    *,
    intent: IntentName,
    auth_level: AuthLevel,
    officer_id: str,
) -> ToolArtifact:
    """Ask what every visitor may ask, so the call serves the intent of a visitor.

    The tools are open and public. Records of taxpayers need a skill for staff (OQ-014).
    """
    server_name, tool_name = tool.split(".", 1)
    return gateway.invoke_tool(
        server_name=server_name,
        tool_name=tool_name,
        arguments=values_of(arguments),
        auth_level=auth_level,
        subject_ref=officer_id,
        call=PlannedCall.alone(intent, sources_of(arguments)),
    )


def execute_field_officer_assist(
    req: FieldOfficerAssistRequest,
    *,
    auth_level: AuthLevel,
    gateway: GovernedMcpGatewayClient,
    audit_ledger: HashChainedAuditLedger,
    vc_trust_registry: IssuerTrustRegistry | None = None,
    border_port: EBorderAndExemptionPort | None = None,
    reconciliation_port: BankPaymentReconciliationPort | None = None,
) -> FieldOfficerAssistResponse:
    """Run one officer task. `auth_level` must come from a server-verified staff session."""
    if auth_level != AuthLevel.STAFF_PASSKEY:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "Field-Officer Assist requires STAFF_PASSKEY authentication (WebAuthn passkey)",
            status_code=403,
        )
    if req.task_type not in _ALLOWED_FIELD_OFFICER_TASKS:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Unsupported Field-Officer task_type '{req.task_type}'; must be one of {sorted(_ALLOWED_FIELD_OFFICER_TASKS)}",
            status_code=400,
        )

    official_portal = "https://etax.nra.gov.ss/"
    if req.task_type == "TARIFF_CHECK":
        hs = _required(req.hs_code, "hs_code")
        cif = _required(req.cif_value_usd, "cif_value_usd")
        tariff_art = _ask_a_public_tool(
            gateway,
            "customs.lookup_tariff",
            {"hs_code": from_person(hs)},
            intent=IntentName.KNOWLEDGE_QA,
            auth_level=auth_level,
            officer_id=req.officer_id,
        )
        art = _ask_a_public_tool(
            gateway,
            "customs.estimate_duties",
            {"hs_code": from_person(hs), "cif_value_usd": from_person(cif)},
            intent=IntentName.KNOWLEDGE_QA,
            auth_level=auth_level,
            officer_id=req.officer_id,
        )
        sc = art.structured_content
        excise_pct = tariff_art.structured_content.get("excise_rate_percent", "0")
        guidance = (
            f"Sample figures, not official rates: HS {sc['hs_code']} (CIF {sc['cif_value_usd']} USD "
            f"@ {sc['boss_official_fx_rate_ssp_per_usd']} SSP/USD = {sc['customs_value_ssp']} SSP): "
            f"Duty rate {sc['duty_rate_percent']}%, excise rate {excise_pct}%, estimated duty {sc['estimated_duty_ssp']} SSP. "
            f"Confirm the official tariff and exchange rate with SSRA Customs before you assess. "
            f"Collect strictly via e-Tax bank remittance (March 2026 cash-free directive)."
        )
        legal_ref = "Customs Service Act 2013 & Financial Act 2024/2025 Tariff Schedule"
    elif req.task_type == "VERIFY_CHANNEL":
        cand = _required(req.candidate_channel, "candidate_channel")
        art = _ask_a_public_tool(
            gateway,
            "official-channels.verify_payment_account",
            {"account_or_portal": from_person(cand)},
            intent=IntentName.VERIFY_OFFICIAL_CHANNEL,
            auth_level=auth_level,
            officer_id=req.officer_id,
        )
        sc = art.structured_content
        guidance = f"{sc['status']}: {sc['guidance']}"
        legal_ref = "SSRA March 2026 Cash-Free Bank Collection Directive"
    elif req.task_type == "VERIFY_OFFLINE_VC":
        reg = vc_trust_registry if vc_trust_registry is not None else IssuerTrustRegistry()
        vc_res = verify_vc_qr_payload(req.vc_qr_payload or "", trust_registry=reg)
        root_note = (
            " [REFERENCE TRUST ROOT — NOT PRODUCTION]" if vc_res.is_reference_trust_root else ""
        )
        cred_label = vc_res.credential_type.value if vc_res.credential_type else "UNKNOWN"
        guidance = f"Offline VC {cred_label} -> {vc_res.status.value}{root_note}: {vc_res.reason}"
        legal_ref = "W3C Verifiable Credentials 2.0 Offline Verification Standard & OQ-019"
    elif req.task_type == "CHECK_EPERMIT":
        active_border = border_port or MockEBorderAndExemptionAdapter()
        ep = active_border.verify_epermit(permit_ref=req.epermit_ref or "")
        guidance = f"E-Permit {ep.permit_ref} ({ep.port_of_entry}) -> {ep.status}: {ep.guidance}"
        legal_ref = "SSRA Mandatory Import E-Permit Directive & Customs Service Act 2013 (OQ-023)"
        official_portal = "https://eservices.gov.ss/"
    elif req.task_type == "CHECK_EXEMPTION_NO_OBJECTION":
        active_border = border_port or MockEBorderAndExemptionAdapter()
        lno = active_border.verify_exemption_no_objection(
            mofp_certificate_ref=req.mofp_certificate_ref or ""
        )
        guidance = (
            f"MoFP Exemption {lno.mofp_certificate_ref} (Letter of No Objection "
            f"{lno.letter_of_no_objection_ref or 'NONE'}) -> {lno.status}: {lno.guidance}"
        )
        legal_ref = "MoFP Ministerial Order No. 001/2024 & SSRA 3-Month Letter of No Objection Protocol (OQ-023)"
        official_portal = "https://eservices.gov.ss/"
    elif req.task_type == "RECONCILE_BANK_RECEIPT":
        active_recon = reconciliation_port or MockBankPaymentReconciliationAdapter()
        rec = active_recon.reconcile_payment_receipt(receipt_ref=req.payment_receipt_ref or "")
        guidance = f"Receipt {rec.receipt_ref} ({rec.channel_type}) -> {rec.reconciliation_status}: {rec.guidance}"
        legal_ref = (
            "Presidential Order No. 35/2025 & March 2026 Cash-Free TSA Bank Directive (OQ-024)"
        )
    else:
        guidance = (
            "Field Compliance Checklist: (1) Verify active TIN certificate from https://etax.nra.gov.ss/; "
            "(2) Verify valid electronic TCC on e-Tax (manual paper TCCs are invalid); "
            "(3) Instruct taxpayer to remit all taxes into designated TSA banks via e-Tax."
        )
        legal_ref = "SSRA Act 2016 (as amended 2023) & Taxation Act 2009"

    vc_input_digest = (
        hashlib.sha256((req.vc_qr_payload or "").encode("utf-8")).hexdigest()
        if req.task_type == "VERIFY_OFFLINE_VC"
        else None
    )
    result_digest = hashlib.sha256(f"{legal_ref}|{guidance}".encode()).hexdigest()
    aud = audit_ledger.append(
        actor=req.officer_id,
        action=f"field_officer.assist.{req.task_type.lower()}",
        resource=f"office://{req.office_code}",
        payload={
            "task_type": req.task_type,
            "hs_code": req.hs_code,
            "epermit_ref": req.epermit_ref,
            "mofp_certificate_ref": req.mofp_certificate_ref,
            "payment_receipt_ref": req.payment_receipt_ref,
            "vc_input_digest": vc_input_digest,
            "result_digest": result_digest,
        },
    )
    return FieldOfficerAssistResponse(
        officer_id=req.officer_id,
        office_code=req.office_code,
        task_type=req.task_type,
        cited_guidance=guidance,
        legal_ref=legal_ref,
        official_portal=official_portal,
        audit_event_hash=aud.hash,
    )
