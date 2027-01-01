"""Signed proof of who a caller is, issued by an identity provider (ADR-051).

A caller may act for a taxpayer only with such a token. It names one taxpayer and one conversation,
lives for five minutes at most, and says when the taxpayer signed in. Who issues it is still open
(OQ-005, OQ-014), so no service has an issuer: this module only checks.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, cast

from cryptography.exceptions import InvalidSignature
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from ssra_core import AuthLevel, McpErrorCode, SSRAError, utc_now

from ssra_security.auth import MAX_CLOCK_SKEW_SECONDS
from ssra_security.base64url import b64url_decode_strict
from ssra_security.keycloak import (
    PRIVATE_JWK_FIELDS,
    compute_jwk_thumbprint,
    load_ed25519_jwk,
    load_p256_jwk,
    verify_es256,
)
from ssra_security.readiness import is_non_development

RUNTIME_AUDIENCE = "ssra-agent-runtime"
CORE_API_AUDIENCE = "ssra-core-api"
MAX_IDENTITY_TOKEN_SECONDS = 300
_MAX_TOKEN_CHARS = 8192
_MAX_KEYS = 16

type _SafeId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_:-]{1,128}$")]
type _EpochSeconds = Annotated[int, Field(ge=0)]


def identity_tokens_required() -> bool:
    """Return whether a request needs a signed token to act for a taxpayer.

    Reference mode has no identity provider and takes a request at its word, unless a key file is set
    or `SSRA_ENV` names an environment other than development.
    """
    return is_non_development() or bool(os.environ.get("SSRA_IDENTITY_JWKS_FILE", "").strip())


class IdentityRefusedError(SSRAError):
    """The caller did not prove who they are. Only `reason_code` says why, and only the log gets it."""

    def __init__(self, reason_code: str) -> None:
        super().__init__(McpErrorCode.NOT_AUTHORIZED, "Sign in again to continue.", status_code=401)
        self.reason_code = reason_code


@dataclass(frozen=True)
class VerifiedIdentity:
    subject_ref: str
    auth_level: AuthLevel
    # When the taxpayer signed in with the stronger method, and None without a step-up.
    step_up_verified_at: datetime | None
    thread_id: str


class IdentityVerifier(Protocol):
    """Checks a token. A service depends on this, not on the way the proof is made."""

    def verify(self, token: str, *, thread_id: str | None) -> VerifiedIdentity:
        """Return who the token proves, or raise `IdentityRefusedError`.

        `thread_id` is the conversation of the request, or None for a request without one.
        """
        ...


class _IdentityClaims(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    iss: str
    sub: _SafeId
    aud: str
    acr: Literal["T1_TIN_BOUND", "T3_STEP_UP"]
    auth_time: _EpochSeconds
    thread_id: _SafeId
    iat: _EpochSeconds
    exp: _EpochSeconds
    jti: _SafeId


@dataclass(frozen=True)
class _VerificationKey:
    alg: str
    check: Callable[[bytes, bytes], None]  # signature, signing input; raises if it does not match


def _can_sign_identities(jwk: Mapping[str, Any]) -> bool:
    kind = (jwk.get("kty"), jwk.get("crv"))
    return jwk.get("use", "sig") == "sig" and kind in {("OKP", "Ed25519"), ("EC", "P-256")}


def _load_key(jwk: Mapping[str, Any]) -> _VerificationKey:
    compute_jwk_thumbprint(dict(jwk))  # Refuses a key with a missing part
    if jwk.get("kty") == "OKP":
        ed25519_key = load_ed25519_jwk(jwk)
        key = _VerificationKey("EdDSA", ed25519_key.verify)
    else:
        p256_key = load_p256_jwk(jwk)
        key = _VerificationKey(
            "ES256", lambda signature, text: verify_es256(p256_key, signature, text)
        )
    if jwk.get("alg", key.alg) != key.alg:
        raise ValueError("the key has another algorithm")
    return key


def _load_keys(text: str) -> dict[str, _VerificationKey]:
    """Return the keys that can sign identity tokens. A provider also lists others, for encryption."""
    document = json.loads(text)
    entries = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(entries, list) or not 1 <= len(entries) <= _MAX_KEYS:
        raise ValueError(f"the file needs a list `keys` with 1 to {_MAX_KEYS} keys")
    keys: dict[str, _VerificationKey] = {}
    seen: set[str] = set()
    for entry in cast("list[Any]", entries):
        kid = entry.get("kid") if isinstance(entry, dict) else None
        if not isinstance(kid, str) or not kid or kid in seen:
            raise ValueError("each key needs a `kid` of its own")
        seen.add(kid)
        jwk = cast("dict[str, Any]", entry)
        if PRIVATE_JWK_FIELDS.intersection(jwk):
            raise ValueError("the file holds a private key")
        if _can_sign_identities(jwk):
            keys[kid] = _load_key(jwk)
    if not keys:
        raise ValueError("the file has no Ed25519 or P-256 key for signatures")
    return keys


def _decode_object(segment: str) -> dict[str, Any]:
    value = json.loads(b64url_decode_strict(segment))
    if not isinstance(value, dict):
        raise ValueError("not a JSON object")
    return cast("dict[str, Any]", value)


class IdentityTokenVerifier:
    """Checks identity tokens with the public keys of a JWKS file.

    A changed file counts from the next token on, so a key can be replaced or withdrawn without a
    restart. While the file cannot be used, every token is refused.
    """

    def __init__(self, *, jwks_file: Path, issuer: str, audience: str) -> None:
        self._jwks_file = jwks_file
        self._issuer = issuer
        self._audience = audience
        self._lock = threading.Lock()
        self._keys: dict[str, _VerificationKey] = {}
        self._loaded_text: str | None = None
        try:
            self._current_keys()
        except (OSError, SSRAError, KeyError, TypeError, ValueError, RecursionError) as exc:
            # The cause can quote the file, which may hold a private key by mistake.
            raise ValueError(
                "SSRA_IDENTITY_JWKS_FILE must name a JWKS file with Ed25519 or P-256 public keys "
                f"({type(exc).__name__})"
            ) from None

    @classmethod
    def from_env(
        cls, audience: str, env: Mapping[str, str] | None = None
    ) -> IdentityTokenVerifier | None:
        """Return the verifier that the settings describe, or None when they name no key file."""
        active_env = os.environ if env is None else env
        jwks_file = (active_env.get("SSRA_IDENTITY_JWKS_FILE") or "").strip()
        issuer = (active_env.get("SSRA_IDENTITY_ISSUER") or "").strip()
        if not jwks_file and not issuer:
            return None
        if not jwks_file or not issuer:
            raise ValueError(
                "set both SSRA_IDENTITY_JWKS_FILE and SSRA_IDENTITY_ISSUER, or none of them"
            )
        return cls(jwks_file=Path(jwks_file), issuer=issuer, audience=audience)

    def _current_keys(self) -> dict[str, _VerificationKey]:
        text = self._jwks_file.read_text(encoding="utf-8")
        with self._lock:
            if text != self._loaded_text:
                self._keys = _load_keys(text)
                self._loaded_text = text
            return self._keys

    def verify(self, token: str, *, thread_id: str | None) -> VerifiedIdentity:
        """Return who the token proves, or raise `IdentityRefusedError`."""
        claims = self._signed_claims(token)
        if claims.iss != self._issuer:
            raise IdentityRefusedError("ISSUER")
        if claims.aud != self._audience:
            raise IdentityRefusedError("AUDIENCE")
        now = utc_now().timestamp()
        if max(claims.iat, claims.auth_time) > now + MAX_CLOCK_SKEW_SECONDS:
            raise IdentityRefusedError("ISSUED_LATER")
        if not 0 < claims.exp - claims.iat <= MAX_IDENTITY_TOKEN_SECONDS:
            raise IdentityRefusedError("LIFETIME")
        if claims.exp <= now:
            raise IdentityRefusedError("EXPIRED")
        if thread_id is not None and claims.thread_id != thread_id:
            raise IdentityRefusedError("THREAD")
        auth_level = AuthLevel(claims.acr)
        return VerifiedIdentity(
            subject_ref=claims.sub,
            auth_level=auth_level,
            step_up_verified_at=(
                datetime.fromtimestamp(claims.auth_time, UTC)
                if auth_level == AuthLevel.T3_STEP_UP
                else None
            ),
            thread_id=claims.thread_id,
        )

    def _signed_claims(self, token: str) -> _IdentityClaims:
        parts = token.split(".") if len(token) <= _MAX_TOKEN_CHARS else []
        if len(parts) != 3:
            raise IdentityRefusedError("MALFORMED")
        try:
            header = _decode_object(parts[0])
            signature = b64url_decode_strict(parts[2])
        except (ValueError, RecursionError):
            raise IdentityRefusedError("MALFORMED") from None
        if "crit" in header:  # Names an extension that a reader must know, and this one knows none
            raise IdentityRefusedError("MALFORMED")
        try:
            keys = self._current_keys()
        except (OSError, SSRAError, KeyError, TypeError, ValueError, RecursionError):
            raise IdentityRefusedError("KEYS_UNAVAILABLE") from None
        kid = header.get("kid")
        key = keys.get(kid) if isinstance(kid, str) else None
        if key is None:
            raise IdentityRefusedError("UNKNOWN_KEY")
        if header.get("alg") != key.alg:
            raise IdentityRefusedError("ALGORITHM")
        try:
            key.check(signature, f"{parts[0]}.{parts[1]}".encode())
        except (InvalidSignature, ValueError):
            raise IdentityRefusedError("SIGNATURE") from None
        try:
            return _IdentityClaims.model_validate(_decode_object(parts[1]))
        except (ValidationError, ValueError, RecursionError):
            raise IdentityRefusedError("CLAIMS") from None
