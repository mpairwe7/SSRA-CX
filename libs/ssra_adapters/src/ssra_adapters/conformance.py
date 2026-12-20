"""Runnable anti-corruption upstream adapter conformance suites (`FLOW-G12`).

Any synthetic reference adapter or future live SSRA integration (`OQ-001`, `OQ-002`,
`OQ-023`, `OQ-024`, `OQ-025`) must satisfy these Protocol, subject-isolation, TIN-masking,
statutory-cap, and fail-closed invariants before promotion.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

from ssra_core import McpErrorCode, SSRAError

from ssra_adapters.fde_ports import (
    B2BEInvoiceValidationRequest,
    BankPaymentReconciliationPort,
    EBorderAndExemptionPort,
    TaxAdmin30InteroperabilityPort,
)
from ssra_adapters.ports import ECustomsPort, ETaxPort

_CANONICAL_MASKED_TIN_RE = re.compile(r"^•{4,}[0-9]{4}$")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _assert_masked_tin(value: str, *, field_name: str) -> None:
    _require(
        _CANONICAL_MASKED_TIN_RE.fullmatch(value) is not None,
        f"{field_name} must use canonical masked TIN format (••••XXXX): {value!r}",
    )


def _assert_decimal(value: str, *, field_name: str, strictly_positive: bool = False) -> None:
    try:
        dec = Decimal(value.strip())
    except InvalidOperation as exc:
        raise AssertionError(f"{field_name} is not a valid decimal: {value!r}") from exc
    valid_bound = dec > 0 if strictly_positive else dec >= 0
    _require(dec.is_finite() and valid_bound, f"{field_name} out of bounds: {value!r}")


def _expect_not_found(fn: Callable[[], object], label: str) -> None:
    try:
        fn()
    except SSRAError as exc:
        _require(
            exc.code == McpErrorCode.NOT_FOUND and exc.status_code == 404,
            f"{label} must raise 404 NOT_FOUND, got {exc.code}/{exc.status_code}",
        )
    else:
        raise AssertionError(f"{label} failed to reject unknown resource")


def verify_etax_port_conformance(
    adapter: ETaxPort,
    *,
    known_subject_ref: str = "sub_taxpayer_amina_01",
    unknown_subject_ref: str = "sub_unknown_conformance_999",
) -> None:
    """Verify `ETaxPort` subject binding, TIN masking, numeric ledger format, and 404 fail-closed isolation (`OQ-001`)."""
    profile = adapter.get_profile_masked(subject_ref=known_subject_ref)
    _require(
        profile.subject_ref == known_subject_ref,
        f"ETaxPort cross-subject violation: expected {known_subject_ref!r}, got {profile.subject_ref!r}",
    )
    _assert_masked_tin(profile.tin_masked, field_name="profile.tin_masked")

    ledger = adapter.get_ledger_balance(subject_ref=known_subject_ref)
    _require(
        ledger.subject_ref == known_subject_ref,
        f"ETaxPort ledger cross-subject violation: expected {known_subject_ref!r}, got {ledger.subject_ref!r}",
    )
    _assert_masked_tin(ledger.tin_masked, field_name="ledger.tin_masked")
    _require(
        profile.tin_masked == ledger.tin_masked,
        f"ETaxPort TIN mask mismatch between profile and ledger: {profile.tin_masked!r} != {ledger.tin_masked!r}",
    )
    _require(ledger.currency == "SSP", f"ETaxPort ledger currency must be SSP: {ledger.currency!r}")
    _assert_decimal(ledger.total_outstanding_ssp, field_name="ledger.total_outstanding_ssp")

    _expect_not_found(
        lambda: adapter.get_profile_masked(subject_ref=unknown_subject_ref),
        "ETaxPort.get_profile_masked",
    )
    _expect_not_found(
        lambda: adapter.get_ledger_balance(subject_ref=unknown_subject_ref),
        "ETaxPort.get_ledger_balance",
    )


def verify_ecustoms_port_conformance(
    adapter: ECustomsPort,
    *,
    known_hs_code: str = "8703.23",
    unknown_hs_code: str = "9999.99",
    known_subject_ref: str = "sub_taxpayer_deng_02",
    unknown_subject_ref: str = "sub_unknown_conformance_999",
) -> None:
    """Verify `ECustomsPort` BoSS FX numeric provenance, HS fail-closed lookup, and subject isolation (`OQ-002`)."""
    tariff = adapter.lookup_tariff(known_hs_code)
    _require(tariff.hs_code == known_hs_code, f"Tariff HS mismatch: {tariff.hs_code!r}")
    _assert_decimal(
        tariff.boss_official_fx_rate_ssp_per_usd,
        field_name="tariff.boss_official_fx_rate_ssp_per_usd",
        strictly_positive=True,
    )
    _assert_decimal(tariff.duty_rate_percent, field_name="tariff.duty_rate_percent")
    _assert_decimal(tariff.excise_rate_percent, field_name="tariff.excise_rate_percent")
    _expect_not_found(lambda: adapter.lookup_tariff(unknown_hs_code), "ECustomsPort.lookup_tariff")

    decl = adapter.get_declaration_status(subject_ref=known_subject_ref)
    _require(
        decl.subject_ref == known_subject_ref,
        f"ECustomsPort declaration cross-subject violation: {decl.subject_ref!r}",
    )
    _assert_decimal(decl.assessed_duty_ssp, field_name="decl.assessed_duty_ssp")
    _expect_not_found(
        lambda: adapter.get_declaration_status(subject_ref=unknown_subject_ref),
        "ECustomsPort.get_declaration_status",
    )


def verify_eborder_exemption_port_conformance(
    adapter: EBorderAndExemptionPort,
    *,
    active_permit_ref: str = "EP-NIM-2026-0042",
    unknown_permit_ref: str = "EP-UNKNOWN-CONFORMANCE-999",
    valid_mofp_ref: str = "MOFP-EX-2026-102",
    expired_mofp_ref: str = "MOFP-EX-2025-009",
    unknown_mofp_ref: str = "MOFP-UNKNOWN-CONFORMANCE-999",
) -> None:
    """Verify `EBorderAndExemptionPort` free-of-charge E-Permit, <=90-day MoFP LNO invariants, and NOT_FOUND checks (`OQ-023`)."""
    permit = adapter.verify_epermit(permit_ref=active_permit_ref)
    _require(
        permit.status == "ACTIVE" and permit.is_free_of_charge is True,
        f"Unexpected E-Permit record: {permit}",
    )
    if permit.issued_for_tin_masked is not None:
        _assert_masked_tin(permit.issued_for_tin_masked, field_name="permit.issued_for_tin_masked")

    missing_permit = adapter.verify_epermit(permit_ref=unknown_permit_ref)
    _require(
        missing_permit.status == "NOT_FOUND",
        f"Unknown E-Permit must return NOT_FOUND, got {missing_permit.status}",
    )

    valid_lno = adapter.verify_exemption_no_objection(mofp_certificate_ref=valid_mofp_ref)
    _require(
        valid_lno.status == "VERIFIED_VALID",
        f"Expected VERIFIED_VALID LNO, got {valid_lno.status}",
    )
    _require(
        valid_lno.valid_from is not None and valid_lno.valid_until is not None,
        "VERIFIED_VALID MoFP LNO must declare valid_from and valid_until dates",
    )
    assert valid_lno.valid_from is not None and valid_lno.valid_until is not None
    span_days = (valid_lno.valid_until - valid_lno.valid_from).days
    _require(
        0 < span_days <= 90 and valid_lno.validity_days == span_days,
        f"MoFP LNO validity_days ({valid_lno.validity_days}) must match positive span_days ({span_days}) <= 90",
    )

    expired_lno = adapter.verify_exemption_no_objection(mofp_certificate_ref=expired_mofp_ref)
    _require(
        expired_lno.status == "EXPIRED_3M_LIMIT",
        f"Expected EXPIRED_3M_LIMIT, got {expired_lno.status}",
    )

    missing_lno = adapter.verify_exemption_no_objection(mofp_certificate_ref=unknown_mofp_ref)
    _require(
        missing_lno.status == "NOT_FOUND",
        f"Unknown MoFP certificate must return NOT_FOUND, got {missing_lno.status}",
    )


def verify_bank_reconciliation_port_conformance(
    adapter: BankPaymentReconciliationPort,
    *,
    reconciled_receipt_ref: str = "TSA-2026-8891",
    prohibited_cash_ref: str = "CASH-ROADBLOCK-01",
    unknown_receipt_ref: str = "TSA-UNKNOWN-CONFORMANCE-999",
) -> None:
    """Verify `BankPaymentReconciliationPort` TSA reconciliation, manual-cash prohibition, and NOT_FOUND checks (`OQ-024`)."""
    tsa = adapter.reconcile_payment_receipt(receipt_ref=reconciled_receipt_ref)
    _require(
        tsa.reconciliation_status == "RECONCILED_TSA" and tsa.channel_type == "ETAX_TSA_BANK",
        f"Expected reconciled TSA receipt, got {tsa}",
    )
    if tsa.amount_ssp is not None:
        _assert_decimal(tsa.amount_ssp, field_name="tsa.amount_ssp", strictly_positive=True)

    cash = adapter.reconcile_payment_receipt(receipt_ref=prohibited_cash_ref)
    _require(
        cash.reconciliation_status == "REJECTED_PROHIBITED_CASH"
        and cash.channel_type == "MANUAL_CASH_PROHIBITED",
        f"Manual cash receipt must be explicitly rejected: {cash}",
    )

    missing = adapter.reconcile_payment_receipt(receipt_ref=unknown_receipt_ref)
    _require(
        missing.reconciliation_status == "NOT_FOUND",
        f"Unknown payment receipt must return NOT_FOUND, got {missing.reconciliation_status}",
    )


def verify_tax_admin_30_port_conformance(
    adapter: TaxAdmin30InteroperabilityPort,
    *,
    known_subject_ref: str = "sub_taxpayer_deng_02",
    unknown_subject_ref: str = "sub_unknown_conformance_999",
) -> None:
    """Verify `TaxAdmin30InteroperabilityPort` deterministic B2B e-Invoice rules & e-Audit subject isolation (`OQ-025`)."""
    ok_res = adapter.validate_b2b_einvoice(
        B2BEInvoiceValidationRequest(
            invoice_id="CONF-INV-001",
            supplier_tin_masked="••••••1234",
            buyer_tin_masked="••••••5678",
            currency="SSP",
            subtotal_amount="500000.00",
            tax_amount="90000.00",
            total_amount="590000.00",
            tax_treatment="STANDARD",
        )
    )
    _require(
        ok_res.valid and ok_res.syntax_ok and ok_res.arithmetic_ok and ok_res.exemption_ref_ok,
        f"Valid B2B e-Invoice rejected: {ok_res}",
    )

    arith_only = adapter.validate_b2b_einvoice(
        B2BEInvoiceValidationRequest(
            invoice_id="CONF-INV-002",
            supplier_tin_masked="••••••1234",
            buyer_tin_masked="••••••5678",
            currency="SSP",
            subtotal_amount="500000.00",
            tax_amount="90000.00",
            total_amount="500000.00",
            tax_treatment="STANDARD",
        )
    )
    _require(
        not arith_only.valid
        and arith_only.syntax_ok
        and not arith_only.arithmetic_ok
        and arith_only.exemption_ref_ok,
        f"Arithmetic-only B2B mismatch must isolate arithmetic_ok=False: {arith_only}",
    )

    lno_only = adapter.validate_b2b_einvoice(
        B2BEInvoiceValidationRequest(
            invoice_id="CONF-INV-003",
            supplier_tin_masked="••••••1234",
            buyer_tin_masked="••••••5678",
            currency="SSP",
            subtotal_amount="500000.00",
            tax_amount="0.00",
            total_amount="500000.00",
            tax_treatment="EXEMPT_WITH_LNO",
            exemption_lno_ref=None,
        )
    )
    _require(
        not lno_only.valid
        and lno_only.syntax_ok
        and lno_only.arithmetic_ok
        and not lno_only.exemption_ref_ok,
        f"Missing exemption LNO ref must isolate exemption_ref_ok=False: {lno_only}",
    )

    neg_syntax = adapter.validate_b2b_einvoice(
        B2BEInvoiceValidationRequest(
            invoice_id="CONF-INV-004",
            supplier_tin_masked="••••••1234",
            buyer_tin_masked="••••••5678",
            currency="SSP",
            subtotal_amount="-100.00",
            tax_amount="0.00",
            total_amount="-100.00",
            tax_treatment="STANDARD",
        )
    )
    _require(
        not neg_syntax.valid
        and not neg_syntax.syntax_ok
        and not neg_syntax.arithmetic_ok
        and neg_syntax.exemption_ref_ok,
        f"Negative invoice amounts must isolate syntax_ok=False: {neg_syntax}",
    )

    eaudit = adapter.get_eaudit_case_status(subject_ref=known_subject_ref)
    _require(
        eaudit.subject_ref == known_subject_ref,
        f"TaxAdmin30 e-Audit cross-subject violation: {eaudit.subject_ref!r}",
    )
    _expect_not_found(
        lambda: adapter.get_eaudit_case_status(subject_ref=unknown_subject_ref),
        "TaxAdmin30.get_eaudit_case_status",
    )
