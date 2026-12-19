"""Tests for FDE December 2026 border, exemption, bank reconciliation & Tax Admin 3.0 ports (Phase 2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from ssra_adapters import (
    B2BEInvoiceValidationRequest,
    MockBankPaymentReconciliationAdapter,
    MockEBorderAndExemptionAdapter,
    MockTaxAdmin30Adapter,
    evaluate_fde_deployment_readiness,
)
from ssra_core import McpErrorCode, SSRAError
from ssra_security import IssuerTrustRegistry, generate_ed25519_issuer_keypair


def test_border_epermit_and_mofp_exemption_adapter_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = MockEBorderAndExemptionAdapter()

    # Production mode fails closed (OQ-023)
    monkeypatch.delenv("SSRA_RUNTIME_MODE", raising=False)
    with pytest.raises(SSRAError) as exc_prod:
        adapter.verify_epermit(permit_ref="EP-NIM-2026-0042")
    assert exc_prod.value.status_code == 503
    assert exc_prod.value.code == McpErrorCode.UPSTREAM_UNAVAILABLE

    with pytest.raises(SSRAError) as exc_ex_prod:
        adapter.verify_exemption_no_objection(mofp_certificate_ref="MOFP-EX-2026-102")
    assert exc_ex_prod.value.status_code == 503

    # Reference mode returns synthetic fixtures with explicit provenance
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    ep = adapter.verify_epermit(permit_ref="EP-NIM-2026-0042")
    assert ep.status == "ACTIVE"
    assert ep.port_of_entry == "Nimule Border Station"
    assert ep.is_free_of_charge is True
    assert ep.is_reference_fixture is True

    ep_missing = adapter.verify_epermit(permit_ref="EP-UNKNOWN-999")
    assert ep_missing.status == "NOT_FOUND"

    lno_valid = adapter.verify_exemption_no_objection(mofp_certificate_ref="MOFP-EX-2026-102")
    assert lno_valid.status == "VERIFIED_VALID"
    assert lno_valid.validity_days <= 90
    assert lno_valid.issuing_authority == "MINISTRY_OF_FINANCE_AND_PLANNING"

    lno_expired = adapter.verify_exemption_no_objection(mofp_certificate_ref="MOFP-EX-2025-009")
    assert lno_expired.status == "EXPIRED_3M_LIMIT"

    lno_missing = adapter.verify_exemption_no_objection(mofp_certificate_ref="MOFP-MISSING")
    assert lno_missing.status == "NOT_FOUND"

    # Circuit breaker OPEN fails closed cleanly
    for _ in range(adapter.circuit_breaker.failure_threshold):
        adapter.circuit_breaker.record_failure()
    with pytest.raises(SSRAError) as exc_cb:
        adapter.verify_epermit(permit_ref="EP-NIM-2026-0042")
    assert exc_cb.value.status_code == 503


def test_bank_reconciliation_rejects_manual_cash_and_fails_closed_in_prod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = MockBankPaymentReconciliationAdapter()

    monkeypatch.delenv("SSRA_RUNTIME_MODE", raising=False)
    with pytest.raises(SSRAError) as exc_prod:
        adapter.reconcile_payment_receipt(receipt_ref="TSA-2026-8891")
    assert exc_prod.value.status_code == 503

    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    rec_ok = adapter.reconcile_payment_receipt(receipt_ref="TSA-2026-8891")
    assert rec_ok.reconciliation_status == "RECONCILED_TSA"
    assert rec_ok.channel_type == "ETAX_TSA_BANK"
    assert rec_ok.is_reference_fixture is True

    rec_cash = adapter.reconcile_payment_receipt(receipt_ref="CASH-ROADBLOCK-01")
    assert rec_cash.reconciliation_status == "REJECTED_PROHIBITED_CASH"
    assert rec_cash.channel_type == "MANUAL_CASH_PROHIBITED"
    assert "Presidential Order" in rec_cash.guidance or "cash" in rec_cash.guidance.lower()

    rec_missing = adapter.reconcile_payment_receipt(receipt_ref="TSA-UNKNOWN")
    assert rec_missing.reconciliation_status == "NOT_FOUND"


def test_tax_admin_30_einvoice_validation_and_subject_bound_eaudit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = MockTaxAdmin30Adapter()
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")

    # 1. Valid B2B e-Invoice arithmetic + syntax check
    valid_res = adapter.validate_b2b_einvoice(
        B2BEInvoiceValidationRequest(
            invoice_id="INV-2026-001",
            supplier_tin_masked="••••••1234",
            buyer_tin_masked="••••••5678",
            currency="SSP",
            subtotal_amount="1000000.00",
            tax_amount="180000.00",
            total_amount="1180000.00",
            tax_treatment="STANDARD",
        )
    )
    assert valid_res.valid is True
    assert valid_res.arithmetic_ok is True
    assert valid_res.issues == ()

    # 2. Arithmetic mismatch + missing exemption LNO ref + invalid numeric syntax
    bad_arith = adapter.validate_b2b_einvoice(
        B2BEInvoiceValidationRequest(
            invoice_id="INV-2026-002",
            supplier_tin_masked="••••••1234",
            buyer_tin_masked="••••••5678",
            currency="SSP",
            subtotal_amount="1000000",
            tax_amount="180000",
            total_amount="1100000",
            tax_treatment="EXEMPT_WITH_LNO",
            exemption_lno_ref=None,
        )
    )
    assert bad_arith.valid is False
    assert bad_arith.arithmetic_ok is False
    assert bad_arith.exemption_ref_ok is False
    assert len(bad_arith.issues) >= 2

    bad_syntax = adapter.validate_b2b_einvoice(
        B2BEInvoiceValidationRequest(
            invoice_id="INV-2026-003",
            supplier_tin_masked="••••••1234",
            buyer_tin_masked="••••••5678",
            currency="USD",
            subtotal_amount="not-a-number",
            tax_amount="-10",
            total_amount="0",
            tax_treatment="ZERO_RATED",
        )
    )
    assert bad_syntax.valid is False
    assert bad_syntax.syntax_ok is False

    neg_vals = adapter.validate_b2b_einvoice(
        B2BEInvoiceValidationRequest(
            invoice_id="INV-2026-004",
            supplier_tin_masked="••••••1234",
            buyer_tin_masked="••••••5678",
            currency="SSP",
            subtotal_amount="-100",
            tax_amount="0",
            total_amount="-100",
            tax_treatment="STANDARD",
        )
    )
    assert neg_vals.valid is False
    assert neg_vals.syntax_ok is False

    # Non-finite, overflow, and excess-magnitude/precision values are rejected cleanly
    for inv_id, sub_s, tax_s, tot_s in (
        ("INV-INF", "Infinity", "0", "Infinity"),
        ("INV-OVF", "1e999999999", "1e999999999", "2e999999999"),
        ("INV-BIG", "1000000000000000000000000000", "0.01", "1000000000000000000000000000"),
    ):
        edge_res = adapter.validate_b2b_einvoice(
            B2BEInvoiceValidationRequest(
                invoice_id=inv_id,
                supplier_tin_masked="••••••1234",
                buyer_tin_masked="••••••5678",
                currency="SSP",
                subtotal_amount=sub_s,
                tax_amount=tax_s,
                total_amount=tot_s,
                tax_treatment="STANDARD",
            )
        )
        assert edge_res.valid is False
        assert edge_res.syntax_ok is False

    # 3. Electronic tax-audit case lookup: repeated 404s must NOT trip the circuit breaker
    for idx in range(4):
        with pytest.raises(SSRAError) as exc_not_found:
            adapter.get_eaudit_case_status(subject_ref=f"sub_unknown_{idx}")
        assert exc_not_found.value.status_code == 404

    audit_ok = adapter.get_eaudit_case_status(subject_ref="sub_taxpayer_deng_02")
    assert audit_ok.stage == "OPEN_DOCUMENT_REQUEST"
    assert audit_ok.is_reference_fixture is True

    monkeypatch.delenv("SSRA_RUNTIME_MODE", raising=False)
    with pytest.raises(SSRAError) as exc_prod:
        adapter.get_eaudit_case_status(subject_ref="sub_taxpayer_deng_02")
    assert exc_prod.value.status_code == 503


def test_fde_deployment_readiness_matrix_is_truthful_and_fail_closed() -> None:
    prod_report = evaluate_fde_deployment_readiness(
        env={"SSRA_RUNTIME_MODE": "production", "SSRA_ENV": "production"},
        trust_registry=IssuerTrustRegistry(),
        durable_db_configured=False,
        durable_outbox_configured=False,
    )
    assert prod_report.runtime_mode == "production"
    assert prod_report.production_go_live_ready is False
    assert prod_report.vc_trust_root_configured is False
    assert prod_report.durable_db_configured is False
    assert len(prod_report.sovereign_errors) >= 1
    gate_ids = {g.gate_id for g in prod_report.gates}
    assert {
        "OQ-001",
        "OQ-002",
        "OQ-006",
        "OQ-015",
        "OQ-019",
        "OQ-023",
        "OQ-024",
        "OQ-025",
    } <= gate_ids

    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:reference.ssra.local",
        key_id="did:web:reference.ssra.local#k1",
    )
    ref_reg = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        is_reference_trust_root=True,
    )
    ref_report = evaluate_fde_deployment_readiness(
        env={"SSRA_RUNTIME_MODE": "reference", "SSRA_ENV": "development"},
        trust_registry=ref_reg,
        durable_db_configured=True,
        durable_outbox_configured=True,
        now=datetime(2026, 12, 18, 12, 0, tzinfo=UTC) + timedelta(seconds=1),
    )
    assert ref_report.runtime_mode == "reference"
    assert ref_report.vc_trust_root_configured is True
    assert ref_report.durable_db_configured is True
    # Reference trust root is never production go-live ready
    assert ref_report.production_go_live_ready is False

    # Production trust root marks OQ-019 READY while remaining open upstream OQs still keep go-live False
    prod_vc_reg = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        is_reference_trust_root=False,
    )
    prod_vc_report = evaluate_fde_deployment_readiness(
        env={"SSRA_RUNTIME_MODE": "production", "SSRA_ENV": "development"},
        trust_registry=prod_vc_reg,
        durable_db_configured=True,
        durable_outbox_configured=True,
    )
    oq019 = next(g for g in prod_vc_report.gates if g.gate_id == "OQ-019")
    assert oq019.ready is True
    assert oq019.status == "READY"
    assert prod_vc_report.production_go_live_ready is False


def test_fde_readiness_uses_process_environ_when_env_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    monkeypatch.setenv("SSRA_SOVEREIGN_MODE", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-violates-sovereign")
    report = evaluate_fde_deployment_readiness()
    assert report.runtime_mode == "reference"
    assert any("OPENAI_API_KEY" in err for err in report.sovereign_errors)
