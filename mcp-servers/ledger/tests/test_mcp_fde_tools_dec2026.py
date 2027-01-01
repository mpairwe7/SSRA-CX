"""Comprehensive contract, security, and OWASP MCP02/03/09 lockfile tests for December 2026 MCP enhancements (ADR-038)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from ssra_core import AuthLevel, McpErrorCode, SSRAError
from ssra_mcp_customs import create_customs_mcp_server
from ssra_mcp_official_channels import create_official_channels_mcp_server
from ssra_mcp_payments_info import create_payments_info_mcp_server
from ssra_mcp_tax_facts import create_tax_facts_mcp_server
from ssra_mcp_tcc import create_tcc_mcp_server
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.tools import GovernedMcpGatewayClient, load_mcp_tool_hash_lock
from ssra_security import (
    IssuerTrustRegistry,
    TokenExchangeService,
    VcCredentialType,
    encode_vc_qr_payload,
    generate_ed25519_issuer_keypair,
    issue_verifiable_credential,
)
from ssra_testing import AsgiTestClient


def _mint_signed_qr(
    *,
    credential_id: str = "urn:ssra:tcc:2026-0042",
    credential_type: VcCredentialType = VcCredentialType.TCC,
    is_reference_trust_root: bool = False,
    revoked_ids: frozenset[str] = frozenset(),
) -> tuple[str, IssuerTrustRegistry]:
    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:ssra.gov.ss",
        key_id="did:web:ssra.gov.ss#ed25519-2026-1",
    )
    now = datetime.now(UTC)
    env = issue_verifiable_credential(
        credential_id=credential_id,
        credential_type=credential_type,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now - timedelta(days=1),
        valid_until=now + timedelta(days=30),
        credential_subject={"tin_masked": "••••5678", "status": "COMPLIANT"},
    )
    registry = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        revoked_ids=revoked_ids,
        is_reference_trust_root=is_reference_trust_root,
    )
    return encode_vc_qr_payload(env), registry


def test_tcc_offline_vc_qr_and_revocation_tools() -> None:
    qr_valid, prod_registry = _mint_signed_qr(is_reference_trust_root=False)
    qr_ref, ref_registry = _mint_signed_qr(
        credential_id="urn:ssra:tcc:ref-001", is_reference_trust_root=True
    )
    qr_revoked, revoked_registry = _mint_signed_qr(
        credential_id="urn:ssra:tcc:revoked-99",
        revoked_ids=frozenset({"urn:ssra:tcc:revoked-99"}),
    )

    # 1. Default server (empty trust registry) fails closed on both tools
    tcc_default = create_tcc_mcp_server()
    unconf = tcc_default.handle_call_tool(
        tool_name="verify_offline_vc_qr",
        arguments={"qr_payload": qr_valid},
        bearer_token=None,
    )
    assert unconf["structuredContent"]["valid"] is False
    assert unconf["structuredContent"]["status"] == "TRUST_ROOT_UNCONFIGURED"
    assert unconf["provenance"]["degraded_mode"] == "NONE"

    rev_unconf = tcc_default.handle_call_tool(
        tool_name="get_vc_revocation_status",
        arguments={"credential_id": "urn:ssra:tcc:2026-0042"},
        bearer_token=None,
    )
    assert rev_unconf["structuredContent"]["status"] == "TRUST_ROOT_UNCONFIGURED"
    assert rev_unconf["structuredContent"]["trust_root_configured"] is False

    # Blank credential_id rejected
    with pytest.raises(SSRAError) as blank_exc:
        tcc_default.handle_call_tool(
            tool_name="get_vc_revocation_status",
            arguments={"credential_id": "     "},
            bearer_token=None,
        )
    assert blank_exc.value.code == McpErrorCode.VALIDATION_FAILED

    # Malformed QR payload (including lone Unicode surrogate) produces safe sha256 record_id
    for malformed_payload in ("NOT_A_VALID_QR_PAYLOAD", "NOT_A_QR\ud800"):
        bad_qr = tcc_default.handle_call_tool(
            tool_name="verify_offline_vc_qr",
            arguments={"qr_payload": malformed_payload},
            bearer_token=None,
        )
        assert bad_qr["structuredContent"]["valid"] is False
        assert bad_qr["structuredContent"]["status"] == "INVALID_FORMAT"
        assert bad_qr["structuredContent"]["record_id"].startswith("vc:verify:sha256:")

    # 2. Configured production trust root -> OFFLINE_VERIFIED
    tcc_prod = create_tcc_mcp_server(vc_trust_registry=prod_registry)
    ok_res = tcc_prod.handle_call_tool(
        tool_name="verify_offline_vc_qr",
        arguments={"qr_payload": qr_valid},
        bearer_token=None,
    )
    assert ok_res["structuredContent"]["valid"] is True
    assert ok_res["structuredContent"]["status"] == "VALID"
    assert ok_res["structuredContent"]["claims"]["tin_masked"] == "••••5678"
    assert ok_res["provenance"]["degraded_mode"] == "OFFLINE_VERIFIED"

    not_rev = tcc_prod.handle_call_tool(
        tool_name="get_vc_revocation_status",
        arguments={"credential_id": "urn:ssra:tcc:2026-0042"},
        bearer_token=None,
    )
    assert not_rev["structuredContent"]["revoked"] is False
    assert not_rev["structuredContent"]["status"] == "NOT_REVOKED_IN_LOCAL_REGISTRY"
    assert not_rev["provenance"]["degraded_mode"] == "OFFLINE_VERIFIED"

    # 3. Reference trust root -> REFERENCE_FIXTURE provenance
    tcc_ref = create_tcc_mcp_server(vc_trust_registry=ref_registry)
    ref_res = tcc_ref.handle_call_tool(
        tool_name="verify_offline_vc_qr",
        arguments={"qr_payload": qr_ref},
        bearer_token=None,
    )
    assert ref_res["structuredContent"]["valid"] is True
    assert ref_res["structuredContent"]["is_reference_trust_root"] is True
    assert ref_res["provenance"]["degraded_mode"] == "REFERENCE_FIXTURE"

    # 4. Revoked credential -> REVOKED on both tools
    tcc_rev = create_tcc_mcp_server(vc_trust_registry=revoked_registry)
    rev_qr = tcc_rev.handle_call_tool(
        tool_name="verify_offline_vc_qr",
        arguments={"qr_payload": qr_revoked},
        bearer_token=None,
    )
    assert rev_qr["structuredContent"]["valid"] is False
    assert rev_qr["structuredContent"]["status"] == "REVOKED"

    rev_chk = tcc_rev.handle_call_tool(
        tool_name="get_vc_revocation_status",
        arguments={"credential_id": "urn:ssra:tcc:revoked-99"},
        bearer_token=None,
    )
    assert rev_chk["structuredContent"]["revoked"] is True
    assert rev_chk["structuredContent"]["status"] == "REVOKED"


def test_customs_epermit_and_mofp_lno_fail_closed_and_reference_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    customs = create_customs_mcp_server()

    # Production mode fails closed (503 OQ-023)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    with pytest.raises(SSRAError) as prod_ep:
        customs.handle_call_tool(
            tool_name="verify_epermit",
            arguments={"permit_ref": "EP-NIM-2026-0042"},
            bearer_token=None,
        )
    assert prod_ep.value.status_code == 503
    assert "OQ-023" in prod_ep.value.message

    with pytest.raises(SSRAError) as prod_lno:
        customs.handle_call_tool(
            tool_name="verify_exemption_no_objection",
            arguments={"mofp_certificate_ref": "MOFP-EX-2026-102"},
            bearer_token=None,
        )
    assert prod_lno.value.status_code == 503

    # Reference mode returns synthetic fixtures with REFERENCE_FIXTURE provenance
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    ep_ok = customs.handle_call_tool(
        tool_name="verify_epermit",
        arguments={"permit_ref": "ep-nim-2026-0042"},
        bearer_token=None,
    )
    assert ep_ok["structuredContent"]["status"] == "ACTIVE"
    assert ep_ok["structuredContent"]["is_free_of_charge"] is True
    assert ep_ok["structuredContent"]["is_reference_fixture"] is True
    assert ep_ok["provenance"]["degraded_mode"] == "REFERENCE_FIXTURE"

    ep_miss = customs.handle_call_tool(
        tool_name="verify_epermit",
        arguments={"permit_ref": "EP-UNKNOWN-9999"},
        bearer_token=None,
    )
    assert ep_miss["structuredContent"]["status"] == "NOT_FOUND"

    lno_ok = customs.handle_call_tool(
        tool_name="verify_exemption_no_objection",
        arguments={"mofp_certificate_ref": "MOFP-EX-2026-102"},
        bearer_token=None,
    )
    assert lno_ok["structuredContent"]["status"] == "VERIFIED_VALID"
    assert lno_ok["structuredContent"]["letter_of_no_objection_ref"] == "SSRA-LNO-2026-0411"
    assert lno_ok["structuredContent"]["validity_days"] == 89
    assert lno_ok["provenance"]["degraded_mode"] == "REFERENCE_FIXTURE"

    lno_miss = customs.handle_call_tool(
        tool_name="verify_exemption_no_objection",
        arguments={"mofp_certificate_ref": "MOFP-UNKNOWN-000"},
        bearer_token=None,
    )
    assert lno_miss["structuredContent"]["status"] == "NOT_FOUND"
    assert lno_miss["structuredContent"]["valid_from"] is None


def test_payments_info_reconcile_payment_receipt_t1_and_cash_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pay = create_payments_info_mcp_server()

    # Anonymous call blocked
    with pytest.raises(SSRAError) as anon_exc:
        pay.handle_call_tool(
            tool_name="reconcile_payment_receipt",
            arguments={"receipt_ref": "TSA-2026-8891"},
            bearer_token=None,
        )
    assert anon_exc.value.code == McpErrorCode.NOT_AUTHORIZED

    tok = pay.token_service.mint_exchanged_token(
        audience="mcp-payments-info",
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_taxpayer_deng_02",
        conversation_id="thr_test",
    )

    # IDOR argument injection blocked by additionalProperties: False
    with pytest.raises(SSRAError) as idor_exc:
        pay.handle_call_tool(
            tool_name="reconcile_payment_receipt",
            arguments={"receipt_ref": "TSA-2026-8891", "tin": "2003005678"},
            bearer_token=f"Bearer {tok}",
        )
    assert idor_exc.value.code == McpErrorCode.VALIDATION_FAILED

    # Production mode fails closed (503 OQ-024)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    with pytest.raises(SSRAError) as prod_exc:
        pay.handle_call_tool(
            tool_name="reconcile_payment_receipt",
            arguments={"receipt_ref": "TSA-2026-8891"},
            bearer_token=f"Bearer {tok}",
        )
    assert prod_exc.value.status_code == 503
    assert "OQ-024" in prod_exc.value.message

    # Reference mode: TSA reconciled & manual cash rejected
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    tsa = pay.handle_call_tool(
        tool_name="reconcile_payment_receipt",
        arguments={"receipt_ref": "TSA-2026-8891"},
        bearer_token=f"Bearer {tok}",
    )
    assert tsa["structuredContent"]["reconciliation_status"] == "RECONCILED_TSA"
    assert tsa["structuredContent"]["amount_ssp"] == "1450000"
    assert tsa["provenance"]["degraded_mode"] == "REFERENCE_FIXTURE"

    cash = pay.handle_call_tool(
        tool_name="reconcile_payment_receipt",
        arguments={"receipt_ref": "CASH-ROADBLOCK-01"},
        bearer_token=f"Bearer {tok}",
    )
    assert cash["structuredContent"]["channel_type"] == "MANUAL_CASH_PROHIBITED"
    assert cash["structuredContent"]["reconciliation_status"] == "REJECTED_PROHIBITED_CASH"


def test_tax_facts_b2b_einvoice_and_eaudit_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    tf = create_tax_facts_mcp_server()

    # T0 deterministic B2B e-Invoice works offline even in production mode
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    monkeypatch.setenv("SSRA_TOKEN_EXCHANGE_SECRET", "synthetic-token-exchange-key-for-this-test")
    inv_ok = tf.handle_call_tool(
        tool_name="validate_b2b_einvoice",
        arguments={
            "invoice_id": "INV-2026-001",
            "supplier_tin_masked": "••••1234",
            "buyer_tin_masked": "••••5678",
            "currency": "SSP",
            "subtotal_amount": "100000.00",
            "tax_amount": "10000.00",
            "total_amount": "110000.00",
            "tax_treatment": "STANDARD",
        },
        bearer_token=None,
    )
    assert inv_ok["structuredContent"]["valid"] is True
    assert Decimal(inv_ok["structuredContent"]["computed_total"]) == Decimal("110000")
    assert inv_ok["provenance"]["degraded_mode"] == "OFFLINE_VERIFIED"

    inv_bad = tf.handle_call_tool(
        tool_name="validate_b2b_einvoice",
        arguments={
            "invoice_id": "INV-2026-002",
            "supplier_tin_masked": "••••1234",
            "buyer_tin_masked": "••••5678",
            "currency": "USD",
            "subtotal_amount": "500.00",
            "tax_amount": "0.00",
            "total_amount": "550.00",
            "tax_treatment": "EXEMPT_WITH_LNO",
        },
        bearer_token=None,
    )
    assert inv_bad["structuredContent"]["valid"] is False
    assert inv_bad["structuredContent"]["arithmetic_ok"] is False
    assert inv_bad["structuredContent"]["exemption_ref_ok"] is False
    assert len(inv_bad["structuredContent"]["issues"]) == 2

    # T1 get_eaudit_case_status: anonymous blocked, production 503, reference subject-bound
    with pytest.raises(SSRAError) as anon_ea:
        tf.handle_call_tool(tool_name="get_eaudit_case_status", arguments={}, bearer_token=None)
    assert anon_ea.value.code == McpErrorCode.NOT_AUTHORIZED

    tok_deng = tf.token_service.mint_exchanged_token(
        audience="mcp-tax-facts",
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_taxpayer_deng_02",
        conversation_id="thr_test",
    )
    with pytest.raises(SSRAError) as prod_ea:
        tf.handle_call_tool(
            tool_name="get_eaudit_case_status",
            arguments={},
            bearer_token=f"Bearer {tok_deng}",
        )
    assert prod_ea.value.status_code == 503

    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    ea_ok = tf.handle_call_tool(
        tool_name="get_eaudit_case_status",
        arguments={},
        bearer_token=f"Bearer {tok_deng}",
    )
    assert ea_ok["structuredContent"]["case_ref_masked"] == "EAUD-2026-••17"
    assert ea_ok["structuredContent"]["stage"] == "OPEN_DOCUMENT_REQUEST"
    assert ea_ok["provenance"]["degraded_mode"] == "REFERENCE_FIXTURE"

    tok_other = tf.token_service.mint_exchanged_token(
        audience="mcp-tax-facts",
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_taxpayer_amina_01",
        conversation_id="thr_test",
    )
    with pytest.raises(SSRAError) as not_found_ea:
        tf.handle_call_tool(
            tool_name="get_eaudit_case_status",
            arguments={},
            bearer_token=f"Bearer {tok_other}",
        )
    assert not_found_ea.value.status_code == 404


def test_official_channels_report_illegal_checkpoint_t2_controls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oc = create_official_channels_mcp_server()
    tok = oc.token_service.mint_exchanged_token(
        audience="mcp-official-channels",
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_taxpayer_amina_01",
        conversation_id="thr_test",
    )
    base_args = {
        "corridor": "JUBA_NIMULE",
        "location_detail": "Nesitu checkpoint south of Juba",
        "summary": "Unidentified collector demanded cash transit fee without e-Tax assessment.",
    }

    # Missing confirmation_token rejected (403)
    with pytest.raises(SSRAError) as no_cfm:
        oc.handle_call_tool(
            tool_name="report_illegal_checkpoint",
            arguments=base_args,
            bearer_token=f"Bearer {tok}",
        )
    assert no_cfm.value.code == McpErrorCode.NOT_AUTHORIZED

    # Production mode fails closed (503 OQ-010/OQ-024)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    cfm_prod = oc.confirmation_manager.issue_token(
        conversation_id="thr_test",
        tool_name="report_illegal_checkpoint",
        arguments=base_args,
        subject_ref="sub_taxpayer_amina_01",
    )
    with pytest.raises(SSRAError) as prod_exc:
        oc.handle_call_tool(
            tool_name="report_illegal_checkpoint",
            arguments={
                **base_args,
                "confirmation_token": cfm_prod.token,
                "idempotency_key": cfm_prod.idempotency_key,
            },
            bearer_token=f"Bearer {tok}",
        )
    assert prod_exc.value.status_code == 503

    # Whitespace-only location_detail rejected (400)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    blank_loc_args = {**base_args, "location_detail": "   "}
    cfm_blank = oc.confirmation_manager.issue_token(
        conversation_id="thr_test",
        tool_name="report_illegal_checkpoint",
        arguments=blank_loc_args,
        subject_ref="sub_taxpayer_amina_01",
    )
    with pytest.raises(SSRAError) as blank_exc:
        oc.handle_call_tool(
            tool_name="report_illegal_checkpoint",
            arguments={
                **blank_loc_args,
                "confirmation_token": cfm_blank.token,
                "idempotency_key": cfm_blank.idempotency_key,
            },
            bearer_token=f"Bearer {tok}",
        )
    assert blank_exc.value.status_code == 400

    # Confirmed reference mode intake + idempotent replay
    cfm_ref = oc.confirmation_manager.issue_token(
        conversation_id="thr_test",
        tool_name="report_illegal_checkpoint",
        arguments=base_args,
        subject_ref="sub_taxpayer_amina_01",
    )
    full_args = {
        **base_args,
        "confirmation_token": cfm_ref.token,
        "idempotency_key": cfm_ref.idempotency_key,
    }
    logged = oc.handle_call_tool(
        tool_name="report_illegal_checkpoint",
        arguments=full_args,
        bearer_token=f"Bearer {tok}",
    )
    assert logged["structuredContent"]["status"] == "REFERENCE_NOT_SAVED_NOT_FORWARDED"
    assert logged["structuredContent"]["corridor"] == "JUBA_NIMULE"
    assert logged["provenance"]["degraded_mode"] == "REFERENCE_FIXTURE"

    replay = oc.handle_call_tool(
        tool_name="report_illegal_checkpoint",
        arguments=full_args,
        bearer_token=f"Bearer {tok}",
    )
    assert replay["structuredContent"]["intake_id"] == logged["structuredContent"]["intake_id"]


def test_owasp_mcp02_03_09_tool_hash_lockfile_and_gateway_elicitation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gw = GovernedMcpGatewayClient()
    assert len(gw.pinned_combined_hashes) == 41

    # 1. Missing lockfile fails closed (403)
    with pytest.raises(SSRAError) as missing_err:
        load_mcp_tool_hash_lock(tmp_path / "does-not-exist.lock.json")
    assert missing_err.value.status_code == 403

    # 2. Malformed JSON lockfile fails closed (403)
    bad_json = tmp_path / "malformed.lock.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(SSRAError) as bad_json_err:
        load_mcp_tool_hash_lock(bad_json)
    assert bad_json_err.value.status_code == 403

    # 3. Empty/invalid schema lockfile fails closed (403)
    empty_tools = tmp_path / "empty.lock.json"
    empty_tools.write_text(json.dumps({"tools": {}}), encoding="utf-8")
    with pytest.raises(SSRAError) as empty_err:
        load_mcp_tool_hash_lock(empty_tools)
    assert empty_err.value.status_code == 403

    # 4. Parity failure (missing a pinned tool key) fails closed (403)
    real_lock_path = (
        Path(__file__).resolve().parents[3] / "infra" / "gateway" / "mcp-tool-hashes.lock.json"
    )
    lock_doc: dict[str, Any] = json.loads(real_lock_path.read_text(encoding="utf-8"))
    parity_doc = json.loads(json.dumps(lock_doc))
    parity_doc["tools"].pop("tcc.verify_offline_vc_qr")
    parity_file = tmp_path / "parity.lock.json"
    parity_file.write_text(json.dumps(parity_doc), encoding="utf-8")
    with pytest.raises(SSRAError) as parity_err:
        GovernedMcpGatewayClient(tool_lock_path=parity_file)
    assert parity_err.value.status_code == 403
    assert "parity failure" in parity_err.value.message

    # 5. Tampered tool digest fails closed (403)
    tampered_doc = json.loads(json.dumps(lock_doc))
    tampered_doc["tools"]["tcc.verify_offline_vc_qr"]["combined_sha256"] = "0" * 64
    tampered_file = tmp_path / "tampered.lock.json"
    tampered_file.write_text(json.dumps(tampered_doc), encoding="utf-8")
    with pytest.raises(SSRAError) as tamper_err:
        GovernedMcpGatewayClient(tool_lock_path=tampered_file)
    assert tamper_err.value.status_code == 403
    assert "tool-hash lock mismatch" in tamper_err.value.message

    # 5b. A tool that calls itself harmless, or its data public, does not start either
    hints = lock_doc["tools"]["cases.create_case"]["annotations"]
    for change in (
        {"data_classification": "PUBLIC"},
        {"annotations": hints | {"readOnlyHint": not hints["readOnlyHint"]}},
        {"annotations": hints | {"openWorldHint": not hints["openWorldHint"]}},
    ):
        changed_doc = json.loads(json.dumps(lock_doc))
        changed_doc["tools"]["cases.create_case"] |= change
        tampered_file.write_text(json.dumps(changed_doc), encoding="utf-8")
        with pytest.raises(SSRAError, match="tool-hash lock mismatch"):
            GovernedMcpGatewayClient(tool_lock_path=tampered_file)

    # 6. Call-time schema drift blocked (403)
    gw.override_pinned_combined_hash_for_testing("knowledge.list_forms", "f" * 64)
    with pytest.raises(SSRAError) as call_drift_err:
        gw.invoke_tool(server_name="knowledge", tool_name="list_forms", arguments={})
    assert call_drift_err.value.status_code == 403

    # 7. agentgateway HTTP dispatch: elicitation/create, unsupported method, and 503 Retry-After
    gw_http = AsgiTestClient(create_agentgateway_app())
    elicit_schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["corridor"],
        "properties": {"corridor": {"type": "string", "enum": ["JUBA_NIMULE", "JUBA_KAYA"]}},
    }
    elicit_token = TokenExchangeService().mint_exchanged_token(
        audience="mcp-official-channels",
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_taxpayer_amina_01",
        conversation_id="thr_test",
    )
    elicit_headers = {
        "Mcp-Method": "elicitation/create",
        "Mcp-Name": "official-channels",
        "Authorization": f"Bearer {elicit_token}",
    }
    r_elicit = gw_http.post(
        "/mcp",
        headers=elicit_headers,
        json={
            "jsonrpc": "2.0",
            "method": "elicitation/create",
            "params": {
                "message": "Select the highway corridor for your checkpoint report.",
                "ui_component": "ConfirmActionSheet",
                "requestedSchema": elicit_schema,
                "response": {"action": "accept", "content": {"corridor": "JUBA_NIMULE"}},
            },
        },
    )
    assert r_elicit.status_code == 200
    assert r_elicit.json()["verdict"]["accepted"] is True

    # Invalid ui_component rejected (400)
    r_bad_ui = gw_http.post(
        "/mcp",
        headers=elicit_headers,
        json={
            "jsonrpc": "2.0",
            "method": "elicitation/create",
            "params": {
                "message": "Select corridor",
                "ui_component": "RawHtmlForm",
                "requestedSchema": elicit_schema,
            },
        },
    )
    assert r_bad_ui.status_code == 400

    # Malformed elicitation response rejected (400 instead of 500)
    r_bad_resp = gw_http.post(
        "/mcp",
        headers=elicit_headers,
        json={
            "jsonrpc": "2.0",
            "method": "elicitation/create",
            "params": {
                "message": "Select corridor",
                "requestedSchema": elicit_schema,
                "response": {"action": "not_an_action"},
            },
        },
    )
    assert r_bad_resp.status_code == 400

    # Unsupported MCP method at agentgateway rejected (400)
    r_unsup = gw_http.post(
        "/mcp",
        headers={"Mcp-Method": "prompts/get", "Mcp-Name": "knowledge"},
        json={"jsonrpc": "2.0", "method": "prompts/get", "params": {}},
    )
    assert r_unsup.status_code == 400

    # 503 upstream failure on agentgateway includes Retry-After: 30 and retryable: True. The gateway
    # refuses /mcp itself in production, so let the call past that gate to reach the failing server.
    monkeypatch.setattr("ssra_runtime.gateway_server.is_reference_mode", lambda: True)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    r_503 = gw_http.post(
        "/mcp",
        headers={"Mcp-Method": "tools/call", "Mcp-Name": "customs"},
        json={
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": "verify_epermit", "arguments": {"permit_ref": "EP-NIM-2026-0042"}},
        },
    )
    assert r_503.status_code == 503
    assert r_503.headers["Retry-After"] == "30"
    assert r_503.json()["error"]["retryable"] is True
    assert r_503.json()["error"]["retry_after_seconds"] == 30

    # 8. CLI tool-hash lockfile check exits 0 cleanly
    import sys

    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
    from generate_mcp_tool_lock import main as lock_main  # type: ignore[import-not-found]

    assert lock_main(["--check"]) == 0
