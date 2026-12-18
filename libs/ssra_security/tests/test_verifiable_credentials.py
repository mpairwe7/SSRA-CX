"""Tests for W3C Verifiable Credentials 2.0 Ed25519 offline verification (Phase 1 / OQ-019)."""

from __future__ import annotations

import base64
import zlib
from datetime import UTC, datetime, timedelta

from ssra_security import (
    IssuerTrustRegistry,
    VcCredentialType,
    VcVerificationStatus,
    decode_vc_qr_payload,
    encode_vc_qr_payload,
    generate_ed25519_issuer_keypair,
    issue_verifiable_credential,
    verify_vc_qr_payload,
    verify_verifiable_credential,
)


def _now() -> datetime:
    return datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)


def test_ed25519_vc_issue_qr_roundtrip_and_offline_verification() -> None:
    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:reference.ssra.local",
        key_id="did:web:reference.ssra.local#key-2026-1",
    )
    registry = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        is_reference_trust_root=True,
    )
    now = _now()
    env = issue_verifiable_credential(
        credential_id="urn:ssra:vc:tcc-001",
        credential_type=VcCredentialType.TCC,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now - timedelta(days=1),
        valid_until=now + timedelta(days=30),
        credential_subject={
            "tin_masked": "••••••1234",
            "tcc_status": "VALID",
            "office_code": "JUBA_HQ",
        },
    )

    qr = encode_vc_qr_payload(env)
    assert qr.startswith("SSRAVC2:")
    decoded = decode_vc_qr_payload(qr)
    assert decoded == env

    res = verify_vc_qr_payload(qr, trust_registry=registry, now=now)
    assert res.valid is True
    assert res.status == VcVerificationStatus.VALID
    assert res.credential_id == "urn:ssra:vc:tcc-001"
    assert res.credential_type == VcCredentialType.TCC
    assert res.is_reference_trust_root is True
    assert res.claims["tcc_status"] == "VALID"
    assert res.valid_until_juba is not None and "+02:00" in res.valid_until_juba


def test_fail_closed_when_trust_root_unconfigured_or_issuer_untrusted() -> None:
    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:reference.ssra.local",
        key_id="did:web:reference.ssra.local#key-1",
    )
    other_kp = generate_ed25519_issuer_keypair(
        issuer="did:web:other.invalid",
        key_id="did:web:other.invalid#key-1",
    )
    now = _now()
    env = issue_verifiable_credential(
        credential_id="urn:ssra:vc:ep-001",
        credential_type=VcCredentialType.E_PERMIT,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now - timedelta(hours=1),
        valid_until=now + timedelta(days=7),
        credential_subject={"permit_ref": "EP-NIM-2026-0042", "port": "NIMULE"},
    )

    empty_registry = IssuerTrustRegistry()
    unconfigured = verify_verifiable_credential(env, trust_registry=empty_registry, now=now)
    assert unconfigured.valid is False
    assert unconfigured.status == VcVerificationStatus.TRUST_ROOT_UNCONFIGURED

    other_registry = IssuerTrustRegistry.from_public_keys(
        {(other_kp.issuer, other_kp.key_id): other_kp.public_key_bytes}
    )
    untrusted = verify_verifiable_credential(env, trust_registry=other_registry, now=now)
    assert untrusted.valid is False
    assert untrusted.status == VcVerificationStatus.UNTRUSTED_ISSUER


def test_tampered_claim_and_corrupt_signature_fail_verification() -> None:
    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:reference.ssra.local",
        key_id="did:web:reference.ssra.local#key-1",
    )
    registry = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        is_reference_trust_root=True,
    )
    now = _now()
    env = issue_verifiable_credential(
        credential_id="urn:ssra:vc:rcpt-001",
        credential_type=VcCredentialType.PAYMENT_RECEIPT,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now - timedelta(minutes=10),
        valid_until=now + timedelta(days=365),
        credential_subject={"receipt_no": "TSA-2026-8891", "amount_ssp": "1450000"},
    )

    tampered = env.model_copy(
        update={"credential_subject": {"receipt_no": "TSA-2026-8891", "amount_ssp": "9999999"}}
    )
    tampered_res = verify_verifiable_credential(tampered, trust_registry=registry, now=now)
    assert tampered_res.valid is False
    assert tampered_res.status == VcVerificationStatus.INVALID_SIGNATURE

    bad_sig = env.model_copy(update={"proof_value": "not-valid-base64!!!"})
    bad_sig_res = verify_verifiable_credential(bad_sig, trust_registry=registry, now=now)
    assert bad_sig_res.valid is False
    assert bad_sig_res.status == VcVerificationStatus.INVALID_SIGNATURE


def test_revocation_expiry_not_yet_valid_and_3month_exemption_cap() -> None:
    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:reference.ssra.local",
        key_id="did:web:reference.ssra.local#key-1",
    )
    now = _now()
    lno = issue_verifiable_credential(
        credential_id="urn:ssra:vc:lno-001",
        credential_type=VcCredentialType.LETTER_OF_NO_OBJECTION,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now - timedelta(days=2),
        valid_until=now + timedelta(days=80),
        credential_subject={"mofp_cert_id": "MOFP-EX-2026-102", "agency": "UN_HUMANITARIAN"},
    )

    revoked_reg = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        revoked_ids=frozenset({"urn:ssra:vc:lno-001"}),
    )
    rev_res = verify_verifiable_credential(lno, trust_registry=revoked_reg, now=now)
    assert rev_res.valid is False
    assert rev_res.status == VcVerificationStatus.REVOKED

    reg = IssuerTrustRegistry.from_public_keys({(kp.issuer, kp.key_id): kp.public_key_bytes})
    assert verify_verifiable_credential(lno, trust_registry=reg, now=now).valid is True

    future_res = verify_verifiable_credential(
        lno, trust_registry=reg, now=now - timedelta(days=5)
    )
    assert future_res.status == VcVerificationStatus.NOT_YET_VALID

    expired_res = verify_verifiable_credential(
        lno, trust_registry=reg, now=now + timedelta(days=90)
    )
    assert expired_res.status == VcVerificationStatus.EXPIRED

    over_90d = issue_verifiable_credential(
        credential_id="urn:ssra:vc:lno-over-90d",
        credential_type=VcCredentialType.LETTER_OF_NO_OBJECTION,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now,
        valid_until=now + timedelta(days=95),
        credential_subject={"mofp_cert_id": "MOFP-EX-2026-103"},
    )
    over_res = verify_verifiable_credential(over_90d, trust_registry=reg, now=now)
    assert over_res.valid is False
    assert over_res.status == VcVerificationStatus.EXCEEDS_MAX_VALIDITY_WINDOW

    inverted = issue_verifiable_credential(
        credential_id="urn:ssra:vc:bad-window",
        credential_type=VcCredentialType.TCC,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now + timedelta(days=5),
        valid_until=now,
        credential_subject={"tin_masked": "••••••1234"},
    )
    inv_res = verify_verifiable_credential(inverted, trust_registry=reg, now=now)
    assert inv_res.status == VcVerificationStatus.INVALID_VALIDITY_WINDOW


def test_malformed_and_oversized_qr_payloads_and_offline_snapshot_vc() -> None:
    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:reference.ssra.local",
        key_id="did:web:reference.ssra.local#key-snap",
    )
    reg = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        is_reference_trust_root=True,
    )
    now = _now()

    for bad_qr in ["", "NOT_SSRA:abc", "SSRAVC2:!!!", "SSRAVC2:" + ("A" * 5000)]:
        res = verify_vc_qr_payload(bad_qr, trust_registry=reg, now=now)
        assert res.valid is False
        assert res.status == VcVerificationStatus.INVALID_FORMAT

    # Zip-bomb guard (>16 KiB decompressed)
    bomb_raw = zlib.compress(b"A" * 30000, level=9)
    bomb_qr = "SSRAVC2:" + base64.urlsafe_b64encode(bomb_raw).decode("ascii").rstrip("=")
    bomb_res = verify_vc_qr_payload(bomb_qr, trust_registry=reg, now=now)
    assert bomb_res.valid is False
    assert bomb_res.status == VcVerificationStatus.INVALID_FORMAT

    # Signed offline statutory snapshot credential (OQ-019)
    snap = issue_verifiable_credential(
        credential_id="urn:ssra:vc:snapshot-2026.10.1",
        credential_type=VcCredentialType.OFFLINE_STATUTORY_SNAPSHOT,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now - timedelta(hours=1),
        valid_until=now + timedelta(days=14),
        credential_subject={
            "snapshot_version": "2026.10.1",
            "manifest_sha256": "a" * 64,
            "approved_by": "SSRA Legal & Policy Directorate (Reference Test)",
        },
    )
    snap_qr = encode_vc_qr_payload(snap)
    snap_res = verify_vc_qr_payload(snap_qr, trust_registry=reg, now=now)
    assert snap_res.valid is True
    assert snap_res.credential_type == VcCredentialType.OFFLINE_STATUTORY_SNAPSHOT
    assert snap_res.claims["snapshot_version"] == "2026.10.1"
