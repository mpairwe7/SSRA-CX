"""Tests for Phase 2 FDE Field-Officer Assist extensions (offline VC, E-Permit, MoFP LNO, bank receipt)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from ssra_core import AuthLevel, SSRAError
from ssra_runtime.field_officer import FieldOfficerAssistRequest, execute_field_officer_assist
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_security import (
    HashChainedAuditLedger,
    IssuerTrustRegistry,
    VcCredentialType,
    encode_vc_qr_payload,
    generate_ed25519_issuer_keypair,
    issue_verifiable_credential,
)


def test_field_officer_offline_vc_epermit_exemption_and_bank_reconciliation() -> None:
    gateway = GovernedMcpGatewayClient()
    audit = HashChainedAuditLedger()
    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:reference.ssra.local",
        key_id="did:web:reference.ssra.local#k-border",
    )
    reg = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        is_reference_trust_root=True,
    )
    now = datetime.now(UTC)
    qr = encode_vc_qr_payload(
        issue_verifiable_credential(
            credential_id="urn:ssra:vc:border-tcc-1",
            credential_type=VcCredentialType.TCC,
            issuer=kp.issuer,
            key_id=kp.key_id,
            private_key_bytes=kp.private_key_bytes,
            valid_from=now - timedelta(hours=1),
            valid_until=now + timedelta(days=30),
            credential_subject={"tin_masked": "••••••1234", "tcc_status": "VALID"},
        )
    )

    # 1. Offline VC verification (verified with reference trust root)
    vc_resp = execute_field_officer_assist(
        FieldOfficerAssistRequest(
            officer_id="off_nimule_01",
            office_code="NIMULE_CUSTOMS",
            task_type="VERIFY_OFFLINE_VC",
            vc_qr_payload=qr,
        ),
        auth_level=AuthLevel.STAFF_PASSKEY,
        gateway=gateway,
        audit_ledger=audit,
        vc_trust_registry=reg,
    )
    assert "VALID" in vc_resp.cited_guidance
    assert "REFERENCE TRUST ROOT" in vc_resp.cited_guidance
    assert vc_resp.audit_event_hash

    # 2. Offline VC verification fails closed when no trust root is configured, with distinct audit hashes
    vc_unconf = execute_field_officer_assist(
        FieldOfficerAssistRequest(
            officer_id="off_nimule_01",
            office_code="NIMULE_CUSTOMS",
            task_type="VERIFY_OFFLINE_VC",
            vc_qr_payload=qr,
        ),
        auth_level=AuthLevel.STAFF_PASSKEY,
        gateway=gateway,
        audit_ledger=audit,
    )
    assert "TRUST_ROOT_UNCONFIGURED" in vc_unconf.cited_guidance
    vc_other = execute_field_officer_assist(
        FieldOfficerAssistRequest(
            officer_id="off_nimule_01",
            office_code="NIMULE_CUSTOMS",
            task_type="VERIFY_OFFLINE_VC",
            vc_qr_payload="SSRAVC2:invalid_other",
        ),
        auth_level=AuthLevel.STAFF_PASSKEY,
        gateway=gateway,
        audit_ledger=audit,
    )
    assert vc_unconf.audit_event_hash != vc_resp.audit_event_hash
    assert vc_other.audit_event_hash != vc_unconf.audit_event_hash
    # Distinct payload digests bind both the scanned VC input and returned verdict
    assert audit.events[0].digest != audit.events[1].digest
    assert audit.events[1].digest != audit.events[2].digest

    # 3. Border E-Permit verification
    ep_resp = execute_field_officer_assist(
        FieldOfficerAssistRequest(
            officer_id="off_nimule_01",
            office_code="NIMULE_CUSTOMS",
            task_type="CHECK_EPERMIT",
            epermit_ref="EP-NIM-2026-0042",
        ),
        auth_level=AuthLevel.STAFF_PASSKEY,
        gateway=gateway,
        audit_ledger=audit,
    )
    assert "ACTIVE" in ep_resp.cited_guidance
    assert "free of charge" in ep_resp.cited_guidance.lower()

    # 4. MoFP Exemption & SSRA 3-month Letter of No Objection verification
    lno_resp = execute_field_officer_assist(
        FieldOfficerAssistRequest(
            officer_id="off_nimule_01",
            office_code="NIMULE_CUSTOMS",
            task_type="CHECK_EXEMPTION_NO_OBJECTION",
            mofp_certificate_ref="MOFP-EX-2026-102",
        ),
        auth_level=AuthLevel.STAFF_PASSKEY,
        gateway=gateway,
        audit_ledger=audit,
    )
    assert "VERIFIED_VALID" in lno_resp.cited_guidance
    assert "Letter of No Objection" in lno_resp.cited_guidance

    # 5. BoSS / Bank Receipt Reconciliation (both valid TSA and prohibited manual cash)
    bank_resp = execute_field_officer_assist(
        FieldOfficerAssistRequest(
            officer_id="off_juba_02",
            office_code="JUBA_HQ",
            task_type="RECONCILE_BANK_RECEIPT",
            payment_receipt_ref="CASH-ROADBLOCK-01",
        ),
        auth_level=AuthLevel.STAFF_PASSKEY,
        gateway=gateway,
        audit_ledger=audit,
    )
    assert "REJECTED_PROHIBITED_CASH" in bank_resp.cited_guidance

    # 6. Non-passkey auth still rejected 403
    with pytest.raises(SSRAError) as exc_auth:
        execute_field_officer_assist(
            FieldOfficerAssistRequest(
                officer_id="off_nimule_01",
                task_type="CHECK_EPERMIT",
            ),
            auth_level=AuthLevel.T1_TIN_BOUND,
            gateway=gateway,
            audit_ledger=audit,
        )
    assert exc_auth.value.status_code == 403
    assert audit.verify_integrity() is True


@pytest.mark.parametrize(
    ("task_type", "given", "missing"),
    [
        ("TARIFF_CHECK", {"cif_value_usd": "10000"}, "hs_code"),
        ("TARIFF_CHECK", {"hs_code": "8703.23"}, "cif_value_usd"),
        ("VERIFY_CHANNEL", {}, "candidate_channel"),
    ],
)
def test_field_officer_task_never_fills_in_a_missing_input(
    task_type: str, given: dict[str, str], missing: str
) -> None:
    with pytest.raises(SSRAError) as refused:
        execute_field_officer_assist(
            FieldOfficerAssistRequest.model_validate(
                {"officer_id": "off_nimule_01", "task_type": task_type, **given}
            ),
            auth_level=AuthLevel.STAFF_PASSKEY,
            gateway=GovernedMcpGatewayClient(),
            audit_ledger=HashChainedAuditLedger(),
        )
    assert refused.value.status_code == 400
    assert missing in refused.value.message


def test_field_officer_tariff_check_says_the_figures_are_samples() -> None:
    guidance = execute_field_officer_assist(
        FieldOfficerAssistRequest(
            officer_id="off_nimule_01",
            task_type="TARIFF_CHECK",
            hs_code="8703.23",
            cif_value_usd="10000",
        ),
        auth_level=AuthLevel.STAFF_PASSKEY,
        gateway=GovernedMcpGatewayClient(),
        audit_ledger=HashChainedAuditLedger(),
    ).cited_guidance
    assert "not official rates" in guidance
    assert "official BoSS rate" not in guidance
