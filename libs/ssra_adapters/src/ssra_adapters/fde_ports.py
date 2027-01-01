"""Forward Deployed Engineering (FDE) anti-corruption ports & reference adapters (ADR-037).

Addresses verified 2025-2026 South Sudan Revenue Authority (SSRA) operational bottlenecks:
1. `EBorderAndExemptionPort` (`OQ-023`): Nimule/border E-Permit checks and Ministry of Finance
   and Planning (MoFP) exemption -> SSRA 3-month Letter of No Objection validation.
2. `BankPaymentReconciliationPort` (`OQ-024`): BoSS / commercial-bank TSA block-account receipt
   reconciliation with explicit rejection of prohibited manual-cash receipts.
3. `TaxAdmin30InteroperabilityPort` (`OQ-025`): OECD Tax Administration 3.0 B2B e-Invoice
   deterministic syntax/arithmetic pre-validation and subject-bound e-Audit case status.
4. `evaluate_fde_deployment_readiness`: Truthful fail-closed deployment readiness matrix.

Governance invariants:
- Never invent statutory rates, thresholds, or live upstream URLs.
- All synthetic reference adapters fail closed (`503 UPSTREAM_UNAVAILABLE`) unless
  `SSRA_RUNTIME_MODE=reference` is explicitly set.
- Every upstream call is guarded by an `UpstreamCircuitBreaker`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal, Inexact, InvalidOperation, Overflow, localcontext
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field
from ssra_core import (
    McpErrorCode,
    SSRAError,
    UpstreamCircuitBreaker,
    utc_now,
)
from ssra_core.deployment import is_reference_mode
from ssra_security import (
    IssuerTrustRegistry,
    evaluate_sovereign_and_production_readiness,
    mask_tin,
)


class EpermitVerificationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    permit_ref: str
    port_of_entry: str
    status: Literal["ACTIVE", "EXPIRED", "NOT_FOUND", "SUSPENDED"]
    issued_for_tin_masked: str | None = None
    is_free_of_charge: Literal[True] = True
    is_reference_fixture: bool
    as_of: datetime
    guidance: str


class ExemptionNoObjectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mofp_certificate_ref: str
    issuing_authority: Literal["MINISTRY_OF_FINANCE_AND_PLANNING"] = (
        "MINISTRY_OF_FINANCE_AND_PLANNING"
    )
    letter_of_no_objection_ref: str | None = None
    status: Literal["VERIFIED_VALID", "EXPIRED_3M_LIMIT", "UNVERIFIED_MISMATCH", "NOT_FOUND"]
    valid_from: date | None = None
    valid_until: date | None = None
    validity_days: int = 0
    is_reference_fixture: bool
    as_of: datetime
    guidance: str


class BankReceiptReconciliationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    receipt_ref: str
    # Who paid, or None when the bank does not say. Only this taxpayer may read the record.
    owner_subject_ref: str | None
    channel_type: Literal[
        "ETAX_TSA_BANK",
        "COMMERCIAL_BANK_BLOCK_ACCOUNT",
        "MANUAL_CASH_PROHIBITED",
        "UNKNOWN",
    ]
    reconciliation_status: Literal[
        "RECONCILED_TSA",
        "PENDING_BANK_SETTLEMENT",
        "REJECTED_PROHIBITED_CASH",
        "NOT_FOUND",
    ]
    amount_ssp: str | None = None
    bank_name: str | None = None
    is_reference_fixture: bool
    as_of: datetime
    guidance: str


class B2BEInvoiceValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    invoice_id: str = Field(min_length=2, max_length=128)
    supplier_tin_masked: str = Field(min_length=4, max_length=32)
    buyer_tin_masked: str = Field(min_length=4, max_length=32)
    currency: Literal["SSP", "USD"]
    subtotal_amount: str
    tax_amount: str
    total_amount: str
    tax_treatment: Literal["STANDARD", "EXEMPT_WITH_LNO", "ZERO_RATED"]
    exemption_lno_ref: str | None = None


class B2BEInvoiceValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    invoice_id: str
    valid: bool
    syntax_ok: bool
    arithmetic_ok: bool
    exemption_ref_ok: bool
    issues: tuple[str, ...]
    computed_total: str | None = None
    standard: Literal["SSRA-B2B-EINVOICE-2022+OECD-TA30"] = "SSRA-B2B-EINVOICE-2022+OECD-TA30"
    as_of: datetime


class EAuditCaseStatusRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    subject_ref: str
    case_ref_masked: str
    module: Literal["SSRA_ELECTRONIC_TAX_AUDIT"] = "SSRA_ELECTRONIC_TAX_AUDIT"
    stage: Literal["OPEN_DOCUMENT_REQUEST", "UNDER_REVIEW", "CLOSED_NO_ADJUSTMENT"]
    outstanding_notice_count: int
    is_reference_fixture: bool
    as_of: datetime
    guidance: str


class FdeGateStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    gate_id: str
    category: str
    ready: bool
    status: Literal["READY", "FAIL_CLOSED_OPEN_QUESTION", "DEGRADED_REFERENCE_ONLY"]
    summary: str


class FdeReadinessReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    runtime_mode: Literal["production", "reference"]
    production_go_live_ready: bool
    vc_trust_root_configured: bool
    durable_db_configured: bool
    sovereign_errors: tuple[str, ...]
    gates: tuple[FdeGateStatus, ...]
    evaluated_at: datetime


class EBorderAndExemptionPort(Protocol):
    def verify_epermit(self, *, permit_ref: str) -> EpermitVerificationRecord: ...
    def verify_exemption_no_objection(
        self, *, mofp_certificate_ref: str
    ) -> ExemptionNoObjectionRecord: ...


class BankPaymentReconciliationPort(Protocol):
    def reconcile_payment_receipt(self, *, receipt_ref: str) -> BankReceiptReconciliationRecord: ...


class TaxAdmin30InteroperabilityPort(Protocol):
    def validate_b2b_einvoice(
        self, req: B2BEInvoiceValidationRequest
    ) -> B2BEInvoiceValidationResult: ...
    def get_eaudit_case_status(self, *, subject_ref: str) -> EAuditCaseStatusRecord: ...


def _require_reference_fixture_mode(open_question: str, capability: str) -> None:
    if not is_reference_mode():
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            f"{capability} is unavailable in production until SSRA approves the live upstream API ({open_question}).",
            status_code=503,
        )


class MockEBorderAndExemptionAdapter:
    """Synthetic reference adapter for Nimule E-Permits & MoFP 3-month Letters of No Objection (OQ-023)."""

    def __init__(self) -> None:
        fixed_time = datetime(2026, 12, 18, 8, 0, tzinfo=UTC)
        self.circuit_breaker = UpstreamCircuitBreaker(upstream_name="ssra-epermit-mofp")
        self._epermits: dict[str, EpermitVerificationRecord] = {
            "EP-NIM-2026-0042": EpermitVerificationRecord(
                permit_ref="EP-NIM-2026-0042",
                port_of_entry="Nimule Border Station",
                status="ACTIVE",
                issued_for_tin_masked=mask_tin("2003005678"),
                is_reference_fixture=True,
                as_of=fixed_time,
                guidance=(
                    "Reference fixture: E-Permit ACTIVE for Nimule clearance. E-Permits are issued "
                    "free of charge; settle customs duties via e-Tax designated bank channels only."
                ),
            ),
        }
        self._exemptions: dict[str, ExemptionNoObjectionRecord] = {
            "MOFP-EX-2026-102": ExemptionNoObjectionRecord(
                mofp_certificate_ref="MOFP-EX-2026-102",
                letter_of_no_objection_ref="SSRA-LNO-2026-0411",
                status="VERIFIED_VALID",
                valid_from=date(2026, 11, 1),
                valid_until=date(2027, 1, 29),
                validity_days=89,
                is_reference_fixture=True,
                as_of=fixed_time,
                guidance=(
                    "Reference fixture: MoFP exemption certificate verified by SSRA; Letter of No "
                    "Objection SSRA-LNO-2026-0411 is within the strict 3-month (<=90 days) validity window."
                ),
            ),
            "MOFP-EX-2025-009": ExemptionNoObjectionRecord(
                mofp_certificate_ref="MOFP-EX-2025-009",
                letter_of_no_objection_ref="SSRA-LNO-2025-0098",
                status="EXPIRED_3M_LIMIT",
                valid_from=date(2025, 6, 1),
                valid_until=date(2025, 8, 30),
                validity_days=90,
                is_reference_fixture=True,
                as_of=fixed_time,
                guidance=(
                    "Reference fixture: MoFP exemption certificate exceeded the 3-month validity "
                    "limit. Applicant must submit a fresh application via https://eservices.gov.ss/."
                ),
            ),
        }

    def verify_epermit(self, *, permit_ref: str) -> EpermitVerificationRecord:
        _require_reference_fixture_mode("OQ-023", "E-Permit verification")
        key = permit_ref.strip().upper()

        def _lookup() -> EpermitVerificationRecord:
            found = self._epermits.get(key)
            if found is not None:
                return found
            return EpermitVerificationRecord(
                permit_ref=key,
                port_of_entry="UNKNOWN",
                status="NOT_FOUND",
                is_reference_fixture=True,
                as_of=utc_now(),
                guidance=(
                    "E-Permit not found in reference registry. Verify the permit on official "
                    "SSRA e-Customs / https://eservices.gov.ss/ before releasing cargo."
                ),
            )

        return self.circuit_breaker.call(_lookup)

    def verify_exemption_no_objection(
        self, *, mofp_certificate_ref: str
    ) -> ExemptionNoObjectionRecord:
        _require_reference_fixture_mode("OQ-023", "MoFP Exemption / Letter of No Objection check")
        key = mofp_certificate_ref.strip().upper()

        def _lookup() -> ExemptionNoObjectionRecord:
            found = self._exemptions.get(key)
            if found is not None:
                return found
            return ExemptionNoObjectionRecord(
                mofp_certificate_ref=key,
                status="NOT_FOUND",
                is_reference_fixture=True,
                as_of=utc_now(),
                guidance=(
                    "Only the Ministry of Finance and Planning grants tax exemptions via "
                    "https://eservices.gov.ss/; SSRA validates approved certificates and issues a "
                    "Letter of No Objection valid for 3 months."
                ),
            )

        return self.circuit_breaker.call(_lookup)


def unknown_receipt(
    receipt_ref: str, *, is_reference_fixture: bool
) -> BankReceiptReconciliationRecord:
    """Return the answer for a receipt that does not exist, or that the reader may not see."""
    return BankReceiptReconciliationRecord(
        receipt_ref=receipt_ref.strip().upper(),
        owner_subject_ref=None,
        channel_type="UNKNOWN",
        reconciliation_status="NOT_FOUND",
        is_reference_fixture=is_reference_fixture,
        as_of=utc_now(),
        guidance=(
            "Receipt reference not found in reference ledger. Do not accept manual paper "
            "receipts; verify remittance via https://etax.nra.gov.ss/ and escalate to Finance."
        ),
    )


class MockBankPaymentReconciliationAdapter:
    """Synthetic reference adapter for BoSS / TSA bank payment receipt reconciliation (OQ-024)."""

    def __init__(self) -> None:
        fixed_time = datetime(2026, 12, 18, 8, 0, tzinfo=UTC)
        self.circuit_breaker = UpstreamCircuitBreaker(upstream_name="ssra-boss-reconciliation")
        self._receipts: dict[str, BankReceiptReconciliationRecord] = {
            "TSA-2026-8891": BankReceiptReconciliationRecord(
                receipt_ref="TSA-2026-8891",
                owner_subject_ref="sub_taxpayer_deng_02",
                channel_type="ETAX_TSA_BANK",
                reconciliation_status="RECONCILED_TSA",
                amount_ssp="1450000",
                bank_name="Bank of South Sudan Designated TSA Block Account (Reference Fixture)",
                is_reference_fixture=True,
                as_of=fixed_time,
                guidance=(
                    "Reference fixture: Electronic e-Tax payment reconciled in TSA block account. "
                    "Proceed with clearance / ledger credit."
                ),
            ),
            "CASH-ROADBLOCK-01": BankReceiptReconciliationRecord(
                receipt_ref="CASH-ROADBLOCK-01",
                owner_subject_ref="sub_taxpayer_deng_02",
                channel_type="MANUAL_CASH_PROHIBITED",
                reconciliation_status="REJECTED_PROHIBITED_CASH",
                amount_ssp=None,
                bank_name=None,
                is_reference_fixture=True,
                as_of=fixed_time,
                guidance=(
                    "REJECTED: Manual cash/roadblock collection is strictly prohibited under "
                    "Presidential Order No. 35/2025 and the March 2026 SSRA cash-free directive. "
                    "Escalate immediately to SSRA SecOps & Internal Affairs via report_scam."
                ),
            ),
        }

    def reconcile_payment_receipt(self, *, receipt_ref: str) -> BankReceiptReconciliationRecord:
        _require_reference_fixture_mode("OQ-024", "BoSS / bank payment receipt reconciliation")
        key = receipt_ref.strip().upper()

        def _lookup() -> BankReceiptReconciliationRecord:
            return self._receipts.get(key) or unknown_receipt(key, is_reference_fixture=True)

        return self.circuit_breaker.call(_lookup)


class MockTaxAdmin30Adapter:
    """OECD Tax Administration 3.0 deterministic B2B e-Invoice pre-validator & e-Audit reference port (OQ-025)."""

    def __init__(self) -> None:
        fixed_time = datetime(2026, 12, 18, 8, 0, tzinfo=UTC)
        self.circuit_breaker = UpstreamCircuitBreaker(upstream_name="ssra-tax-admin-30")
        self._eaudit_cases: dict[str, EAuditCaseStatusRecord] = {
            "sub_taxpayer_deng_02": EAuditCaseStatusRecord(
                subject_ref="sub_taxpayer_deng_02",
                case_ref_masked="EAUD-2026-••17",
                stage="OPEN_DOCUMENT_REQUEST",
                outstanding_notice_count=1,
                is_reference_fixture=True,
                as_of=fixed_time,
                guidance=(
                    "Reference fixture: 1 open electronic tax-audit document request. Upload "
                    "requested schedules only through the authenticated SSRA e-Tax audit portal."
                ),
            ),
        }

    def validate_b2b_einvoice(
        self, req: B2BEInvoiceValidationRequest
    ) -> B2BEInvoiceValidationResult:
        """Deterministically validate B2B e-Invoice numeric syntax, exact arithmetic, and exemption proof linkage."""
        issues: list[str] = []
        syntax_ok = True
        arithmetic_ok = False
        computed_total_str: str | None = None
        max_supported = Decimal("1e18")

        try:
            with localcontext() as ctx:
                ctx.prec = 38
                ctx.traps[Overflow] = True
                ctx.traps[Inexact] = True
                subtotal = Decimal(req.subtotal_amount.strip())
                tax = Decimal(req.tax_amount.strip())
                total = Decimal(req.total_amount.strip())
                vals = (subtotal, tax, total)
                if not all(v.is_finite() for v in vals):
                    syntax_ok = False
                    issues.append("Invoice monetary fields must be finite decimal values.")
                elif any(v < 0 for v in vals):
                    syntax_ok = False
                    issues.append("Invoice monetary fields must be non-negative decimal values.")
                elif any(v > max_supported for v in vals):
                    syntax_ok = False
                    issues.append(
                        "Invoice monetary fields exceed maximum supported magnitude (1e18)."
                    )
                else:
                    computed = subtotal + tax
                    computed_total_str = str(computed.normalize())
                    if computed == total:
                        arithmetic_ok = True
                    else:
                        issues.append(
                            f"Arithmetic mismatch: subtotal ({subtotal}) + tax ({tax}) = {computed} != total ({total})."
                        )
        except (InvalidOperation, Overflow, Inexact):
            syntax_ok = False
            issues.append(
                "Invalid, overflowed, or excess-precision decimal value in subtotal_amount, tax_amount, or total_amount."
            )

        exemption_ref_ok = True
        if req.tax_treatment == "EXEMPT_WITH_LNO" and not (req.exemption_lno_ref or "").strip():
            exemption_ref_ok = False
            issues.append(
                "EXEMPT_WITH_LNO treatment requires a verified SSRA Letter of No Objection reference."
            )

        return B2BEInvoiceValidationResult(
            invoice_id=req.invoice_id,
            valid=syntax_ok and arithmetic_ok and exemption_ref_ok,
            syntax_ok=syntax_ok,
            arithmetic_ok=arithmetic_ok,
            exemption_ref_ok=exemption_ref_ok,
            issues=tuple(issues),
            computed_total=computed_total_str,
            as_of=utc_now(),
        )

    def get_eaudit_case_status(self, *, subject_ref: str) -> EAuditCaseStatusRecord:
        _require_reference_fixture_mode("OQ-025", "Electronic tax-audit case status")

        def _lookup() -> EAuditCaseStatusRecord | None:
            return self._eaudit_cases.get(subject_ref)

        rec = self.circuit_breaker.call(_lookup)
        if rec is None:
            raise SSRAError(
                McpErrorCode.NOT_FOUND,
                f"No electronic tax-audit case found for subject_ref '{subject_ref}'",
                status_code=404,
            )
        return rec


def evaluate_fde_deployment_readiness(
    env: Mapping[str, str] | None = None,
    *,
    trust_registry: IssuerTrustRegistry | None = None,
    durable_db_configured: bool = False,
    durable_outbox_configured: bool = False,
    now: datetime | None = None,
) -> FdeReadinessReport:
    """Compute a truthful, fail-closed FDE go-live readiness matrix across SSRA open questions."""
    active_env: Mapping[str, str] = env if env is not None else os.environ
    mode_raw = (active_env.get("SSRA_RUNTIME_MODE") or "production").strip().lower()
    runtime_mode: Literal["production", "reference"] = (
        "reference" if mode_raw == "reference" else "production"
    )
    sovereign_errors = tuple(evaluate_sovereign_and_production_readiness(active_env))
    vc_configured = bool(trust_registry and trust_registry.is_configured)
    vc_prod_trusted = bool(
        vc_configured and trust_registry and not trust_registry.is_reference_trust_root
    )

    gates: tuple[FdeGateStatus, ...] = (
        FdeGateStatus(
            gate_id="OQ-001",
            category="e-Tax Core API",
            ready=False,
            status="FAIL_CLOSED_OPEN_QUESTION",
            summary="Awaiting SSRA ICT live e-Tax API schema & sandbox credentials; mock adapter reference-only.",
        ),
        FdeGateStatus(
            gate_id="OQ-002",
            category="e-Customs Platform API",
            ready=False,
            status="FAIL_CLOSED_OPEN_QUESTION",
            summary="Awaiting SSRA Customs live declaration & tariff API; mock adapter reference-only.",
        ),
        FdeGateStatus(
            gate_id="OQ-006",
            category="BoSS Payment Channels",
            ready=False,
            status="FAIL_CLOSED_OPEN_QUESTION",
            summary="Payment reference generation disabled pending SSRA Finance & BoSS sign-off.",
        ),
        FdeGateStatus(
            gate_id="OQ-015",
            category="Durable DB, RLS & Outbox",
            ready=durable_db_configured and durable_outbox_configured,
            status=(
                "READY"
                if (durable_db_configured and durable_outbox_configured)
                else "FAIL_CLOSED_OPEN_QUESTION"
            ),
            summary=(
                "SQLAlchemy durable outbox, checkpoints, and RLS configured."
                if (durable_db_configured and durable_outbox_configured)
                else "Process-local fixtures active; configure PostgreSQL 18 + NATS JetStream publisher."
            ),
        ),
        FdeGateStatus(
            gate_id="OQ-019",
            category="Offline W3C VC 2.0 Trust Root",
            ready=vc_prod_trusted,
            status=(
                "READY"
                if vc_prod_trusted
                else ("DEGRADED_REFERENCE_ONLY" if vc_configured else "FAIL_CLOSED_OPEN_QUESTION")
            ),
            summary=(
                "SSRA production Ed25519 trust root configured for offline QR verification."
                if vc_prod_trusted
                else (
                    "Reference Ed25519 keypair active for testing only; not authorized for production."
                    if vc_configured
                    else "No SSRA Ed25519 trust root provisioned; offline verification fails closed."
                )
            ),
        ),
        FdeGateStatus(
            gate_id="OQ-023",
            category="Border E-Permit & MoFP LNO API",
            ready=False,
            status="FAIL_CLOSED_OPEN_QUESTION",
            summary="Typed port & circuit breaker ready; awaiting live Nimule E-Permit & MoFP e-Services API.",
        ),
        FdeGateStatus(
            gate_id="OQ-024",
            category="BoSS / Bank Receipt Reconciliation",
            ready=False,
            status="FAIL_CLOSED_OPEN_QUESTION",
            summary="Typed TSA reconciliation & manual-cash rejection port ready; awaiting BoSS feed.",
        ),
        FdeGateStatus(
            gate_id="OQ-025",
            category="Tax Admin 3.0 B2B e-Invoice & e-Audit",
            ready=False,
            status="FAIL_CLOSED_OPEN_QUESTION",
            summary="Deterministic B2B e-Invoice pre-validator active; awaiting live e-Audit & CTC gateway.",
        ),
    )

    production_go_live_ready = (
        runtime_mode == "production" and len(sovereign_errors) == 0 and all(g.ready for g in gates)
    )
    return FdeReadinessReport(
        runtime_mode=runtime_mode,
        production_go_live_ready=production_go_live_ready,
        vc_trust_root_configured=vc_configured,
        durable_db_configured=durable_db_configured,
        sovereign_errors=sovereign_errors,
        gates=gates,
        evaluated_at=(now or utc_now()).astimezone(UTC),
    )
