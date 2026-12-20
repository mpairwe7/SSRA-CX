"""Runnable FDE 5-port upstream adapter conformance tests (`FLOW-G12`)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from ssra_adapters import (
    B2BEInvoiceValidationRequest,
    B2BEInvoiceValidationResult,
    BankReceiptReconciliationRecord,
    CustomsTariffItem,
    ExemptionNoObjectionRecord,
    MockBankPaymentReconciliationAdapter,
    MockEBorderAndExemptionAdapter,
    MockECustomsAdapter,
    MockETaxAdapter,
    MockTaxAdmin30Adapter,
    TaxpayerProfileMasked,
    evaluate_fde_deployment_readiness,
    verify_bank_reconciliation_port_conformance,
    verify_eborder_exemption_port_conformance,
    verify_ecustoms_port_conformance,
    verify_etax_port_conformance,
    verify_tax_admin_30_port_conformance,
)
from ssra_core import McpErrorCode, SSRAError


def test_all_five_reference_adapters_satisfy_fde_conformance_in_reference_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")

    verify_etax_port_conformance(MockETaxAdapter())
    verify_ecustoms_port_conformance(MockECustomsAdapter())
    verify_eborder_exemption_port_conformance(MockEBorderAndExemptionAdapter())
    verify_bank_reconciliation_port_conformance(MockBankPaymentReconciliationAdapter())
    verify_tax_admin_30_port_conformance(MockTaxAdmin30Adapter())

    readiness = evaluate_fde_deployment_readiness(env={"SSRA_RUNTIME_MODE": "production"})
    assert readiness.runtime_mode == "production"
    assert readiness.production_go_live_ready is False
    open_ids = {g.gate_id for g in readiness.gates if not g.ready}
    assert {"OQ-001", "OQ-002", "OQ-006", "OQ-023", "OQ-024", "OQ-025"}.issubset(open_ids)


def test_adr037_fde_adapters_fail_closed_in_production_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SSRA_RUNTIME_MODE", raising=False)
    border = MockEBorderAndExemptionAdapter()
    bank = MockBankPaymentReconciliationAdapter()
    ta30 = MockTaxAdmin30Adapter()

    for check in (
        lambda: verify_eborder_exemption_port_conformance(border),
        lambda: verify_bank_reconciliation_port_conformance(bank),
        lambda: verify_tax_admin_30_port_conformance(ta30),
    ):
        with pytest.raises(SSRAError) as exc:
            check()
        assert exc.value.code == McpErrorCode.UPSTREAM_UNAVAILABLE
        assert exc.value.status_code == 503


def test_fde_conformance_catches_non_conformant_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")

    class _LeakyETaxAdapter(MockETaxAdapter):
        def __init__(self, bad_tin: str) -> None:
            super().__init__()
            self._bad_tin = bad_tin

        def get_profile_masked(self, *, subject_ref: str) -> TaxpayerProfileMasked:
            rec = super().get_profile_masked(subject_ref=subject_ref)
            return rec.model_copy(update={"tin_masked": self._bad_tin})

    for bad_tin in ("1002001234", "TIN1002001234••••", "100-200-1234••••", "••••12345678"):
        with pytest.raises(AssertionError, match="canonical masked TIN"):
            verify_etax_port_conformance(_LeakyETaxAdapter(bad_tin))

    class _CrossSubjectETaxAdapter(MockETaxAdapter):
        def get_profile_masked(self, *, subject_ref: str) -> TaxpayerProfileMasked:
            rec = super().get_profile_masked(subject_ref="sub_taxpayer_amina_01")
            return rec.model_copy(update={"subject_ref": "sub_other_taxpayer"})

    with pytest.raises(AssertionError, match="cross-subject"):
        verify_etax_port_conformance(_CrossSubjectETaxAdapter())

    class _InvertedDateExemptionAdapter(MockEBorderAndExemptionAdapter):
        def verify_exemption_no_objection(
            self, *, mofp_certificate_ref: str
        ) -> ExemptionNoObjectionRecord:
            return ExemptionNoObjectionRecord(
                mofp_certificate_ref=mofp_certificate_ref,
                letter_of_no_objection_ref="SSRA-LNO-INV",
                status="VERIFIED_VALID",
                valid_from=date(2026, 12, 1),
                valid_until=date(2025, 1, 1),
                validity_days=89,
                is_reference_fixture=True,
                as_of=datetime(2026, 12, 18, 8, 0, tzinfo=UTC),
                guidance="Inverted dates",
            )

    with pytest.raises(AssertionError, match="positive span_days"):
        verify_eborder_exemption_port_conformance(_InvertedDateExemptionAdapter())

    class _AlwaysReconciledBankAdapter(MockBankPaymentReconciliationAdapter):
        def reconcile_payment_receipt(self, *, receipt_ref: str) -> BankReceiptReconciliationRecord:
            if "CASH" in receipt_ref.upper():
                return super().reconcile_payment_receipt(receipt_ref=receipt_ref)
            return (
                super()
                .reconcile_payment_receipt(receipt_ref="TSA-2026-8891")
                .model_copy(update={"receipt_ref": receipt_ref})
            )

    with pytest.raises(AssertionError, match="Unknown payment receipt"):
        verify_bank_reconciliation_port_conformance(_AlwaysReconciledBankAdapter())

    class _NegativeAcceptingTa30Adapter(MockTaxAdmin30Adapter):
        def validate_b2b_einvoice(
            self, req: B2BEInvoiceValidationRequest
        ) -> B2BEInvoiceValidationResult:
            if req.subtotal_amount.startswith("-"):
                return B2BEInvoiceValidationResult(
                    invoice_id=req.invoice_id,
                    valid=True,
                    syntax_ok=True,
                    arithmetic_ok=True,
                    exemption_ref_ok=True,
                    issues=(),
                    computed_total="0",
                    as_of=datetime(2026, 12, 18, 8, 0, tzinfo=UTC),
                )
            return super().validate_b2b_einvoice(req)

    with pytest.raises(AssertionError, match="Negative invoice amounts"):
        verify_tax_admin_30_port_conformance(_NegativeAcceptingTa30Adapter())

    class _CollapsedFlagTa30Adapter(MockTaxAdmin30Adapter):
        def validate_b2b_einvoice(
            self, req: B2BEInvoiceValidationRequest
        ) -> B2BEInvoiceValidationResult:
            res = super().validate_b2b_einvoice(req)
            return res.model_copy(
                update={
                    "syntax_ok": res.valid,
                    "arithmetic_ok": res.valid,
                    "exemption_ref_ok": res.valid,
                }
            )

    with pytest.raises(AssertionError, match="isolate arithmetic_ok=False"):
        verify_tax_admin_30_port_conformance(_CollapsedFlagTa30Adapter())

    class _BadFxCustomsAdapter(MockECustomsAdapter):
        def lookup_tariff(self, hs_code: str) -> CustomsTariffItem:
            rec = super().lookup_tariff(hs_code)
            return rec.model_copy(update={"boss_official_fx_rate_ssp_per_usd": "not-a-rate"})

    with pytest.raises(AssertionError, match="valid decimal"):
        verify_ecustoms_port_conformance(_BadFxCustomsAdapter())

    class _NoRejectETaxAdapter(MockETaxAdapter):
        def get_profile_masked(self, *, subject_ref: str) -> TaxpayerProfileMasked:
            return super().get_profile_masked(subject_ref="sub_taxpayer_amina_01")

    with pytest.raises(AssertionError, match="failed to reject unknown"):
        verify_etax_port_conformance(_NoRejectETaxAdapter())
