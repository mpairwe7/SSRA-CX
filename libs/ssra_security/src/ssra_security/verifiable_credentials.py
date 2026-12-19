"""W3C Verifiable Credentials 2.0 offline Ed25519 verification engine (ADR-037 / OQ-019).

Implements compact offline QR verification (`SSRAVC2:<base64url(zlib(json))>`) for SSRA
Tax Compliance Certificates (TCC), Nimule/border E-Permits, MoFP/SSRA Letters of No Objection
(enforcing the 90-day / 3-month statutory validity cap), TSA bank payment receipts, and signed
offline statutory snapshots.

Security invariants:
1. Fails closed (`TRUST_ROOT_UNCONFIGURED` / `UNTRUSTED_ISSUER`) unless the issuer's Ed25519
   public key is explicitly provisioned in `IssuerTrustRegistry`. Never trusts embedded keys.
2. Enforces W3C Data Integrity `eddsa-jcs-2022` (`SHA256(proofConfig) || SHA256(document)`),
   zip-bomb decompression limits, revocation checks, and `Africa/Juba` (`UTC+02:00`) validity windows.
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

W3C_VC_V2_CONTEXT = "https://www.w3.org/ns/credentials/v2"
SSRA_VC_QR_PREFIX = "SSRAVC2:"
_MAX_QR_PAYLOAD_CHARS = 4096
_MAX_DECOMPRESSED_BYTES = 16384
_MAX_CLOCK_SKEW = timedelta(seconds=60)
_LETTER_OF_NO_OBJECTION_MAX_VALIDITY = timedelta(days=90)
_JUBA_TZ = ZoneInfo("Africa/Juba")


class VcCredentialType(StrEnum):
    TCC = "TCC"
    E_PERMIT = "E_PERMIT"
    LETTER_OF_NO_OBJECTION = "LETTER_OF_NO_OBJECTION"
    PAYMENT_RECEIPT = "PAYMENT_RECEIPT"
    OFFLINE_STATUTORY_SNAPSHOT = "OFFLINE_STATUTORY_SNAPSHOT"


class VcVerificationStatus(StrEnum):
    VALID = "VALID"
    TRUST_ROOT_UNCONFIGURED = "TRUST_ROOT_UNCONFIGURED"
    UNTRUSTED_ISSUER = "UNTRUSTED_ISSUER"
    REVOKED = "REVOKED"
    INVALID_VALIDITY_WINDOW = "INVALID_VALIDITY_WINDOW"
    EXCEEDS_MAX_VALIDITY_WINDOW = "EXCEEDS_MAX_VALIDITY_WINDOW"
    NOT_YET_VALID = "NOT_YET_VALID"
    EXPIRED = "EXPIRED"
    INVALID_SIGNATURE = "INVALID_SIGNATURE"
    INVALID_FORMAT = "INVALID_FORMAT"


@dataclass(frozen=True)
class Ed25519IssuerKeyPair:
    issuer: str
    key_id: str
    private_key_bytes: bytes
    public_key_bytes: bytes


class VerifiableCredentialEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    context: tuple[str, ...] = (W3C_VC_V2_CONTEXT,)
    id: str = Field(min_length=3, max_length=256)
    credential_type: VcCredentialType
    issuer: str = Field(min_length=3, max_length=256)
    key_id: str = Field(min_length=3, max_length=256)
    valid_from: datetime
    valid_until: datetime
    credential_subject: dict[str, str]
    proof_type: Literal["DataIntegrityProof"] = "DataIntegrityProof"
    cryptosuite: Literal["eddsa-jcs-2022"] = "eddsa-jcs-2022"
    proof_value: str = Field(min_length=1, max_length=256)


class VcVerificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    valid: bool
    status: VcVerificationStatus
    reason: str
    credential_id: str | None = None
    credential_type: VcCredentialType | None = None
    issuer: str | None = None
    key_id: str | None = None
    valid_until_juba: str | None = None
    is_reference_trust_root: bool = False
    verified_at: datetime
    claims: dict[str, str] = Field(default_factory=dict)


class IssuerTrustRegistry:
    """Immutable trust-root & revocation store for offline W3C VC 2.0 verification."""

    def __init__(
        self,
        *,
        public_keys: Mapping[tuple[str, str], bytes] | None = None,
        revoked_ids: frozenset[str] = frozenset(),
        is_reference_trust_root: bool = False,
    ) -> None:
        self._keys: dict[tuple[str, str], bytes] = dict(public_keys or {})
        self._revoked_ids: frozenset[str] = revoked_ids
        self.is_reference_trust_root: bool = is_reference_trust_root

    @classmethod
    def from_public_keys(
        cls,
        public_keys: Mapping[tuple[str, str], bytes],
        *,
        revoked_ids: frozenset[str] = frozenset(),
        is_reference_trust_root: bool = False,
    ) -> IssuerTrustRegistry:
        return cls(
            public_keys=public_keys,
            revoked_ids=revoked_ids,
            is_reference_trust_root=is_reference_trust_root,
        )

    @property
    def is_configured(self) -> bool:
        return bool(self._keys)

    def lookup_public_key(self, issuer: str, key_id: str) -> bytes | None:
        return self._keys.get((issuer, key_id))

    def is_revoked(self, credential_id: str) -> bool:
        return credential_id in self._revoked_ids


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * ((4 - len(encoded) % 4) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


def _canonical_signing_input(
    *,
    context: tuple[str, ...],
    credential_id: str,
    credential_type: VcCredentialType,
    issuer: str,
    key_id: str,
    valid_from: datetime,
    valid_until: datetime,
    credential_subject: Mapping[str, str],
) -> bytes:
    """Compute W3C Data Integrity `eddsa-jcs-2022` hash concatenation: SHA256(proofConfig) || SHA256(doc)."""
    proof_config = {
        "@context": list(context),
        "cryptosuite": "eddsa-jcs-2022",
        "proofPurpose": "assertionMethod",
        "type": "DataIntegrityProof",
        "verificationMethod": key_id,
    }
    document = {
        "@context": list(context),
        "credentialSubject": dict(sorted(credential_subject.items())),
        "id": credential_id,
        "issuer": issuer,
        "type": ["VerifiableCredential", credential_type.value],
        "validFrom": valid_from.astimezone(UTC).isoformat(),
        "validUntil": valid_until.astimezone(UTC).isoformat(),
    }
    proof_jcs = json.dumps(proof_config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    doc_jcs = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return (
        hashlib.sha256(proof_jcs.encode("utf-8")).digest()
        + hashlib.sha256(doc_jcs.encode("utf-8")).digest()
    )


def generate_ed25519_issuer_keypair(*, issuer: str, key_id: str) -> Ed25519IssuerKeyPair:
    """Generate an Ed25519 issuer keypair for signing W3C VC 2.0 credentials."""
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    return Ed25519IssuerKeyPair(
        issuer=issuer,
        key_id=key_id,
        private_key_bytes=priv.private_bytes(
            encoding=Encoding.Raw,
            format=PrivateFormat.Raw,
            encryption_algorithm=NoEncryption(),
        ),
        public_key_bytes=pub.public_bytes(
            encoding=Encoding.Raw,
            format=PublicFormat.Raw,
        ),
    )


def issue_verifiable_credential(
    *,
    credential_id: str,
    credential_type: VcCredentialType,
    issuer: str,
    key_id: str,
    private_key_bytes: bytes,
    valid_from: datetime,
    valid_until: datetime,
    credential_subject: Mapping[str, str],
) -> VerifiableCredentialEnvelope:
    """Sign and emit a W3C Verifiable Credential 2.0 envelope using Ed25519."""
    vf_utc = valid_from.astimezone(UTC)
    vu_utc = valid_until.astimezone(UTC)
    signing_input = _canonical_signing_input(
        context=(W3C_VC_V2_CONTEXT,),
        credential_id=credential_id,
        credential_type=credential_type,
        issuer=issuer,
        key_id=key_id,
        valid_from=vf_utc,
        valid_until=vu_utc,
        credential_subject=credential_subject,
    )
    priv = Ed25519PrivateKey.from_private_bytes(private_key_bytes)
    sig = priv.sign(signing_input)
    return VerifiableCredentialEnvelope(
        id=credential_id,
        credential_type=credential_type,
        issuer=issuer,
        key_id=key_id,
        valid_from=vf_utc,
        valid_until=vu_utc,
        credential_subject=dict(credential_subject),
        proof_value=_b64url_encode(sig),
    )


def encode_vc_qr_payload(envelope: VerifiableCredentialEnvelope) -> str:
    """Encode a signed VC envelope into the compact `SSRAVC2:` QR wire format enforcing decoder bounds."""
    raw = envelope.model_dump_json().encode("utf-8")
    if len(raw) > _MAX_DECOMPRESSED_BYTES:
        raise ValueError(
            f"Serialized VC envelope ({len(raw)} bytes) exceeds max limit ({_MAX_DECOMPRESSED_BYTES} bytes)"
        )
    compressed = zlib.compress(raw, level=9)
    encoded = f"{SSRA_VC_QR_PREFIX}{_b64url_encode(compressed)}"
    if len(encoded) > _MAX_QR_PAYLOAD_CHARS:
        raise ValueError(
            f"Encoded SSRAVC2 QR payload ({len(encoded)} chars) exceeds max limit ({_MAX_QR_PAYLOAD_CHARS} chars)"
        )
    return encoded


def decode_vc_qr_payload(qr_payload: str) -> VerifiableCredentialEnvelope:
    """Decode and validate a `SSRAVC2:` QR string with strict decompression bounds."""
    trimmed = qr_payload.strip()
    if not trimmed.startswith(SSRA_VC_QR_PREFIX) or len(trimmed) > _MAX_QR_PAYLOAD_CHARS:
        raise ValueError("Invalid or oversized SSRAVC2 QR payload")
    body = trimmed[len(SSRA_VC_QR_PREFIX) :]
    compressed = _b64url_decode(body)
    decompressor = zlib.decompressobj()
    raw = decompressor.decompress(compressed, _MAX_DECOMPRESSED_BYTES + 1)
    if len(raw) > _MAX_DECOMPRESSED_BYTES or not decompressor.eof:
        raise ValueError("Decompressed VC QR payload exceeds size limit")
    return VerifiableCredentialEnvelope.model_validate_json(raw.decode("utf-8"))


def verify_verifiable_credential(
    envelope: VerifiableCredentialEnvelope,
    *,
    trust_registry: IssuerTrustRegistry,
    now: datetime | None = None,
) -> VcVerificationResult:
    """Deterministically verify a W3C VC 2.0 envelope offline against a trust registry."""
    check_time = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        vf_utc = envelope.valid_from.astimezone(UTC)
        vu_utc = envelope.valid_until.astimezone(UTC)
        juba_until = vu_utc.astimezone(_JUBA_TZ).isoformat()
    except (OverflowError, OSError, ValueError):
        return VcVerificationResult(
            valid=False,
            status=VcVerificationStatus.INVALID_FORMAT,
            reason="Credential timestamp is outside valid Africa/Juba conversion bounds.",
            credential_id=envelope.id,
            credential_type=envelope.credential_type,
            issuer=envelope.issuer,
            key_id=envelope.key_id,
            is_reference_trust_root=trust_registry.is_reference_trust_root,
            verified_at=check_time,
        )

    def _fail(status: VcVerificationStatus, reason: str) -> VcVerificationResult:
        return VcVerificationResult(
            valid=False,
            status=status,
            reason=reason,
            credential_id=envelope.id,
            credential_type=envelope.credential_type,
            issuer=envelope.issuer,
            key_id=envelope.key_id,
            valid_until_juba=juba_until,
            is_reference_trust_root=trust_registry.is_reference_trust_root,
            verified_at=check_time,
        )

    if not trust_registry.is_configured:
        return _fail(
            VcVerificationStatus.TRUST_ROOT_UNCONFIGURED,
            "No SSRA-approved offline verification trust root is configured (OQ-019).",
        )

    pub_bytes = trust_registry.lookup_public_key(envelope.issuer, envelope.key_id)
    if pub_bytes is None:
        return _fail(
            VcVerificationStatus.UNTRUSTED_ISSUER,
            f"Issuer '{envelope.issuer}' with key_id '{envelope.key_id}' is not in the trust root.",
        )

    if trust_registry.is_revoked(envelope.id):
        return _fail(
            VcVerificationStatus.REVOKED,
            f"Credential '{envelope.id}' has been revoked in the SSRA revocation registry.",
        )

    if vu_utc <= vf_utc:
        return _fail(
            VcVerificationStatus.INVALID_VALIDITY_WINDOW,
            "Credential valid_until must be strictly later than valid_from.",
        )

    if (
        envelope.credential_type == VcCredentialType.LETTER_OF_NO_OBJECTION
        and (vu_utc - vf_utc) > _LETTER_OF_NO_OBJECTION_MAX_VALIDITY
    ):
        return _fail(
            VcVerificationStatus.EXCEEDS_MAX_VALIDITY_WINDOW,
            "MoFP/SSRA Letter of No Objection exceeds the strict 90-day (3-month) validity limit.",
        )

    if check_time + _MAX_CLOCK_SKEW < vf_utc:
        return _fail(
            VcVerificationStatus.NOT_YET_VALID,
            "Credential is not yet valid in Africa/Juba time.",
        )

    if check_time - _MAX_CLOCK_SKEW > vu_utc:
        return _fail(
            VcVerificationStatus.EXPIRED,
            f"Credential expired on {juba_until} (Africa/Juba).",
        )

    signing_input = _canonical_signing_input(
        context=envelope.context,
        credential_id=envelope.id,
        credential_type=envelope.credential_type,
        issuer=envelope.issuer,
        key_id=envelope.key_id,
        valid_from=vf_utc,
        valid_until=vu_utc,
        credential_subject=envelope.credential_subject,
    )
    try:
        sig_bytes = _b64url_decode(envelope.proof_value)
        Ed25519PublicKey.from_public_bytes(pub_bytes).verify(sig_bytes, signing_input)
    except (InvalidSignature, ValueError):
        return _fail(
            VcVerificationStatus.INVALID_SIGNATURE,
            "Ed25519 cryptographic signature verification failed; payload may be tampered.",
        )

    return VcVerificationResult(
        valid=True,
        status=VcVerificationStatus.VALID,
        reason="Cryptographic Ed25519 signature, trust root, revocation, and Africa/Juba validity verified offline.",
        credential_id=envelope.id,
        credential_type=envelope.credential_type,
        issuer=envelope.issuer,
        key_id=envelope.key_id,
        valid_until_juba=juba_until,
        is_reference_trust_root=trust_registry.is_reference_trust_root,
        verified_at=check_time,
        claims=dict(envelope.credential_subject),
    )


def verify_vc_qr_payload(
    qr_payload: str,
    *,
    trust_registry: IssuerTrustRegistry,
    now: datetime | None = None,
) -> VcVerificationResult:
    """Decode and cryptographically verify a compact `SSRAVC2:` offline QR payload."""
    check_time = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        envelope = decode_vc_qr_payload(qr_payload)
    except (ValueError, zlib.error, UnicodeDecodeError, ValidationError):
        return VcVerificationResult(
            valid=False,
            status=VcVerificationStatus.INVALID_FORMAT,
            reason="Malformed, corrupted, or oversized SSRAVC2 QR credential payload.",
            is_reference_trust_root=trust_registry.is_reference_trust_root,
            verified_at=check_time,
        )
    return verify_verifiable_credential(envelope, trust_registry=trust_registry, now=check_time)
