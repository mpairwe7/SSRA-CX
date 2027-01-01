"""Keycloak 26.x OAuth 2.1 / FAPI 2.0 / RFC 8693 / WebAuthn Passkey Security Guard (`libs/ssra_security/src/ssra_security/keycloak.py`).

Implements October 2026 Keycloak 26.x security mitigations (Section 12.1 & ADR-012):
- CVE-2026-16089: Binds OAuth 2.0 authorization codes to `client_id` + PKCE `S256` challenge.
- CVE-2026-1035 & CVE-2026-37982: Enforces atomic single-use `jti` consumption for refresh & WebAuthn action tokens.
- CVE-2026-3009: Rejects tokens issued via disabled or non-allowlisted Identity Providers (`idp`).
- CVE-2026-8830: Validates server-side WebAuthn passkey COSE algorithms (`ES256`, `EdDSA`) and `acr` claims.
- CVE-2026-37979: Enforces local audience (`aud`) and `azp` verification on all OIDC tokens.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlparse, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from ssra_core import McpErrorCode, SSRAError, new_id, utc_now

from ssra_security.base64url import b64url_decode_strict, b64url_encode
from ssra_security.replay_store import SecurityReplayStore, ceil_ttl_seconds

ALLOWED_WEBAUTHN_ALGORITHMS: frozenset[str] = frozenset({"ES256", "EdDSA", "-7", "-8"})
ALLOWED_JWT_SIGNING_ALGORITHMS: frozenset[str] = frozenset({"ES256", "RS256", "PS256", "EdDSA"})
# Keycloak refuses the whole realm file when a scope mapping has any other field.
SCOPE_MAPPING_FIELDS: frozenset[str] = frozenset(
    {"self", "client", "clientTemplate", "clientScope", "roles"}
)
ALLOWED_IDP_ALIASES: frozenset[str] = frozenset({"ssra-national-idp", "keycloak-local"})
ALLOWED_TOKEN_EXCHANGE_ACTORS: frozenset[str] = frozenset(
    {"ssra-agent-runtime", "ssra-agentgateway", "ssra-web-bff", "ssra-staff-console"}
)
REQUIRED_KEYCLOAK_CLIENTS: frozenset[str] = frozenset(
    {
        "ssra-web-bff",
        "ssra-staff-console",
        "ssra-api",
        "ssra-agentgateway",
        "mcp-knowledge",
        "mcp-tax-facts",
        "mcp-official-channels",
        "mcp-taxpayer",
        "mcp-ledger",
        "mcp-payments-info",
        "mcp-tcc",
        "mcp-customs",
        "mcp-cases",
        "mcp-appointments",
        "mcp-notifications",
    }
)


_FORBIDDEN_PROD_HOST_SUBSTRINGS: tuple[str, ...] = (
    "ngrok",
    ".hf.space",
    "localhost",
    "127.0.0.1",
)


def _is_valid_bff_uri(
    uri: Any,
    *,
    expected_paths: tuple[str, ...],
    allow_dev_uris: bool = False,
) -> bool:
    if not isinstance(uri, str) or "*" in uri:
        return False
    parsed = urlparse(uri)
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if not allow_dev_uris and (
        parsed.scheme != "https" or any(bad in host for bad in _FORBIDDEN_PROD_HOST_SUBSTRINGS)
    ):
        return False
    return (
        parsed.username is None
        and parsed.password is None
        and parsed.path in expected_paths
        and not parsed.query
        and not parsed.fragment
        and (
            parsed.scheme == "https"
            or (allow_dev_uris and parsed.scheme == "http" and host in {"127.0.0.1", "localhost"})
        )
    )


def validate_keycloak_realm_export(
    realm_data: dict[str, Any],
    *,
    allow_dev_uris: bool = False,
) -> bool:
    """Verify October 2026 Keycloak 26.x realm security, passkey, and RFC 8693 V2 token-exchange invariants."""
    if realm_data.get("realm") != "ssra" or realm_data.get("sslRequired") != "all":
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Keycloak realm must be 'ssra' with sslRequired='all'",
            status_code=400,
        )
    if (
        realm_data.get("revokeRefreshToken") is not True
        or realm_data.get("refreshTokenMaxReuse") != 0
        or realm_data.get("bruteForceProtected") is not True
    ):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Keycloak realm must enforce refresh-token rotation (maxReuse=0) and bruteForceProtected=True",
            status_code=400,
        )
    algs = set(realm_data.get("webAuthnPolicySignatureAlgorithms", []))
    if not algs or not algs.issubset(ALLOWED_WEBAUTHN_ALGORITHMS):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Keycloak WebAuthn policy must restrict algorithms to ES256 and EdDSA",
            status_code=400,
        )
    clients = realm_data.get("clients", [])
    client_map = {str(c.get("clientId")): c for c in clients if isinstance(c, dict)}
    missing = REQUIRED_KEYCLOAK_CLIENTS - set(client_map)
    if missing:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Keycloak realm missing required OAuth 2.1 clients: {sorted(missing)}",
            status_code=400,
        )
    for cid in REQUIRED_KEYCLOAK_CLIENTS:
        c = client_map[cid]
        attrs = c.get("attributes", {})
        if (
            c.get("enabled") is not True
            or c.get("publicClient") is not False
            or c.get("implicitFlowEnabled") is not False
            or c.get("directAccessGrantsEnabled") is not False
            or attrs.get("pkce.code.challenge.method") != "S256"
            or attrs.get("token.exchange.standard.enabled") != "true"
        ):
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                f"Keycloak client '{cid}' must be enabled, confidential, forbid implicit/direct grants (CVE-2026-7571), enforce PKCE S256, and enable standard token exchange V2",
                status_code=400,
            )
    for dpop_cid in ("ssra-web-bff", "ssra-staff-console", "ssra-api", "ssra-agentgateway"):
        dpop_client = client_map[dpop_cid]
        dpop_attrs = dpop_client.get("attributes", {})
        is_interactive_bff = dpop_cid in ("ssra-web-bff", "ssra-staff-console")
        redirect_uris = dpop_client.get("redirectUris", [])
        web_origins = dpop_client.get("webOrigins", [])
        post_logout_raw = str(dpop_attrs.get("post.logout.redirect.uris") or "").strip()
        post_logout_uris = [u.strip() for u in post_logout_raw.split("##") if u.strip()]
        console_fapi_ok = dpop_cid != "ssra-staff-console" or (
            dpop_attrs.get("require.pushed.authorization.requests") == "true"
            and dpop_attrs.get("default.acr.values") == "urn:ssra:acr:passkey"
            and dpop_attrs.get("minimum.acr.value") == "urn:ssra:acr:passkey"
        )
        redirect_ok = not is_interactive_bff or (
            isinstance(redirect_uris, list)
            and bool(redirect_uris)
            and all(
                _is_valid_bff_uri(
                    u, expected_paths=("/signin/callback",), allow_dev_uris=allow_dev_uris
                )
                for u in redirect_uris
            )
            and isinstance(web_origins, list)
            and bool(web_origins)
            and all(
                _is_valid_bff_uri(o, expected_paths=("", "/"), allow_dev_uris=allow_dev_uris)
                for o in web_origins
            )
            and bool(post_logout_uris)
            and all(
                _is_valid_bff_uri(
                    u, expected_paths=("/en", "/signin"), allow_dev_uris=allow_dev_uris
                )
                for u in post_logout_uris
            )
            and dpop_attrs.get("exclude.session.state.from.auth.response") == "true"
            and console_fapi_ok
        )
        bcl_url_ok = not is_interactive_bff or (
            dpop_client.get("frontchannelLogout") is False
            and bool(str(dpop_attrs.get("backchannel.logout.url") or "").strip())
            and redirect_ok
        )
        dpop_ok = (
            dpop_attrs.get("oauth2.dpop.bound.access.tokens") == "true"
            and dpop_attrs.get("backchannel.logout.session.required") == "true"
            and dpop_attrs.get("backchannel.logout.revoke.offline.tokens") == "true"
            and bcl_url_ok
        )
        if not dpop_ok:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                f"Keycloak client '{dpop_cid}' must enforce RFC 9449 DPoP-bound access tokens and OIDC backchannel logout session/offline revocation (CVE-2026-107623)",
                status_code=400,
            )
    idps = realm_data.get("identityProviders", [])
    idp_ok = bool(idps) and all(
        isinstance(idp, dict)
        and idp.get("trustEmail") is False
        and isinstance(idp.get("config"), dict)
        and idp["config"].get("validateSignature") == "true"
        for idp in idps
    )
    if not idp_ok:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Keycloak identityProviders must enforce trustEmail=False (CVE-2026-14781) and validateSignature='true' (CVE-2026-18569)",
            status_code=400,
        )
    for idp in idps:
        config = idp["config"]
        keys_from = urlsplit(str(config.get("jwksUrl") or ""))
        if config.get("useJwksUrl") == "true" and keys_from.scheme != "https":
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                f"Keycloak does not import identity provider '{idp.get('alias')}' without an https jwksUrl",
                status_code=400,
            )
        if idp.get("enabled") is not False and (keys_from.hostname or "").endswith(".invalid"):
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                f"Identity provider '{idp.get('alias')}' has no real address yet and must stay disabled",
                status_code=400,
            )
    scope_mappings = realm_data.get("scopeMappings", [])
    console_scope_roles: set[str] = set()
    if isinstance(scope_mappings, list):
        for sm in scope_mappings:
            unknown = set(sm) - SCOPE_MAPPING_FIELDS if isinstance(sm, dict) else set()
            if unknown:
                raise SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    f"Keycloak does not import a scope mapping with the fields {sorted(unknown)}",
                    status_code=400,
                )
            if isinstance(sm, dict) and sm.get("client") == "ssra-staff-console":
                roles_list = sm.get("roles", [])
                if isinstance(roles_list, list):
                    console_scope_roles.update(str(r) for r in roles_list)
    if not {"ssra_staff", "ssra_admin", "ssra_auditor"}.issubset(console_scope_roles):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Keycloak realm scopeMappings for 'ssra-staff-console' must allow ssra_staff, ssra_admin, and ssra_auditor roles",
            status_code=400,
        )
    events_ok = (
        realm_data.get("eventsEnabled") is True and realm_data.get("adminEventsEnabled") is True
    )
    if not events_ok:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Keycloak realm must enable security events and admin audit events (ASVS 5.0 V16)",
            status_code=400,
        )
    return True


PRIVATE_JWK_FIELDS: frozenset[str] = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})
_MAX_DPOP_PROOF_BYTES = 8192


def _canonicalize_htu(uri: str) -> str:
    try:
        parsed = urlsplit(uri)
        port = parsed.port
    except ValueError as exc:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "Malformed RFC 9449 DPoP htu URI",
            status_code=401,
        ) from exc
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or not host:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "RFC 9449 DPoP htu must be an http or https URI with a host",
            status_code=401,
        )
    is_default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    host_str = f"[{host}]" if ":" in host else host
    netloc = host_str if (port is None or is_default_port) else f"{host_str}:{port}"
    return f"{scheme}://{netloc}{parsed.path}"


def compute_jwk_thumbprint(jwk: dict[str, Any]) -> str:
    """Compute the RFC 7638 SHA-256 JWK thumbprint for a public EC, OKP, or RSA key."""
    if PRIVATE_JWK_FIELDS.intersection(jwk):
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "RFC 9449 DPoP JWK must be a public key without private key fields",
            status_code=401,
        )
    kty = jwk.get("kty")
    required_by_kty: dict[str, tuple[str, ...]] = {
        "EC": ("crv", "kty", "x", "y"),
        "OKP": ("crv", "kty", "x"),
        "RSA": ("e", "kty", "n"),
    }
    fields = required_by_kty.get(str(kty))
    if fields is None:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            f"Unsupported RFC 9449 DPoP JWK key type '{kty}'",
            status_code=401,
        )
    canonical: dict[str, str] = {}
    for field_name in fields:
        val = jwk.get(field_name)
        if not isinstance(val, str) or not val:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Malformed RFC 9449 DPoP JWK missing '{field_name}'",
                status_code=401,
            )
        canonical[field_name] = val
    raw = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return b64url_encode(hashlib.sha256(raw).digest())


def load_ed25519_jwk(jwk: Mapping[str, Any]) -> ed25519.Ed25519PublicKey:
    """Return the key of an OKP/Ed25519 JWK; raise KeyError, TypeError or ValueError for another."""
    if jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
        raise ValueError("EdDSA requires OKP/Ed25519 JWK")
    return ed25519.Ed25519PublicKey.from_public_bytes(b64url_decode_strict(jwk["x"]))


def load_p256_jwk(jwk: Mapping[str, Any]) -> ec.EllipticCurvePublicKey:
    """Return the key of an EC/P-256 JWK; raise KeyError, TypeError or ValueError for another."""
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise ValueError("ES256 requires EC/P-256 JWK")
    x_bytes = b64url_decode_strict(jwk["x"])
    y_bytes = b64url_decode_strict(jwk["y"])
    if len(x_bytes) != 32 or len(y_bytes) != 32:
        raise ValueError("ES256 coordinates must be 32 bytes")
    return ec.EllipticCurvePublicNumbers(
        int.from_bytes(x_bytes, "big"),
        int.from_bytes(y_bytes, "big"),
        ec.SECP256R1(),
    ).public_key()


def verify_es256(key: ec.EllipticCurvePublicKey, signature: bytes, signing_input: bytes) -> None:
    """Verify a JWS ES256 signature (`r` and `s`, 32 bytes each); raise if it is not valid."""
    if len(signature) != 64:
        raise ValueError("ES256 requires a 64-byte raw signature")
    der_sig = encode_dss_signature(
        int.from_bytes(signature[:32], "big"),
        int.from_bytes(signature[32:], "big"),
    )
    key.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))


def _verify_dpop_jws_signature(
    *,
    alg: str,
    jwk: dict[str, Any],
    signing_input: bytes,
    signature: bytes,
) -> None:
    try:
        kty = jwk.get("kty")
        if alg == "EdDSA":
            load_ed25519_jwk(jwk).verify(signature, signing_input)
            return
        if alg == "ES256":
            verify_es256(load_p256_jwk(jwk), signature, signing_input)
            return
        if alg in ("RS256", "PS256"):
            if kty != "RSA":
                raise ValueError("RS256/PS256 requires RSA JWK")
            n_int = int.from_bytes(b64url_decode_strict(jwk["n"]), "big")
            e_int = int.from_bytes(b64url_decode_strict(jwk["e"]), "big")
            if n_int.bit_length() < 2048 or e_int < 3:
                raise ValueError("RSA key modulus must be >= 2048 bits")
            pub_rsa = rsa.RSAPublicNumbers(e_int, n_int).public_key()
            pad: padding.AsymmetricPadding = (
                padding.PKCS1v15()
                if alg == "RS256"
                else padding.PSS(
                    mgf=padding.MGF1(hashes.SHA256()),
                    salt_length=padding.PSS.DIGEST_LENGTH,
                )
            )
            pub_rsa.verify(signature, signing_input, pad, hashes.SHA256())
            return
        raise ValueError(f"Unsupported alg '{alg}'")
    except (InvalidSignature, KeyError, TypeError, ValueError) as exc:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "Invalid RFC 9449 DPoP proof signature or public JWK",
            status_code=401,
        ) from exc


class DpopProofClaims(BaseModel):
    """RFC 9449 §4.2 Demonstrating Proof-of-Possession (DPoP) JWT proof claims."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    jti: str = Field(min_length=4)
    htm: str = Field(min_length=3)
    htu: str = Field(min_length=8)
    iat: datetime
    ath: str | None = None
    cnf_jkt: str = Field(min_length=8)


class BackchannelLogoutClaims(BaseModel):
    """OIDC Back-Channel Logout 1.0 (§2.4 & §2.6) `logout+jwt` token claims."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    jti: str = Field(min_length=4)
    iss: str = Field(min_length=1)
    aud: str = Field(min_length=1)
    sub: str | None = None
    sid: str | None = None
    events: dict[str, dict[str, Any]]
    iat: datetime
    exp: datetime
    nonce: str | None = None
    jwt_alg: str = "ES256"


class ParRequestRecord(BaseModel):
    """RFC 9126 Pushed Authorization Request (`request_uri`) single-use realm-bound record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_uri: str
    realm: str
    client_id: str
    code_challenge_s256: str
    expires_at: datetime


class KeycloakOidcClaims(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    jti: str = Field(min_length=4)
    iss: str = "https://sso.ssra.gov.ss/realms/ssra"
    sub: str = Field(min_length=1)
    aud: str = Field(min_length=1)
    azp: str = Field(min_length=1)
    acr: Literal[
        "urn:ssra:acr:otp-t1",
        "urn:ssra:acr:t3-step-up",
        "urn:ssra:acr:passkey",
    ]
    idp: str = "ssra-national-idp"
    webauthn_alg: str | None = None
    exp: datetime


MAX_CONSUMED_JTIS = 4096
DEFAULT_JTI_TTL_SECONDS = 300
_WEBAUTHN_SIGN_COUNT_LOCK = threading.Lock()
_SHARED_WEBAUTHN_SIGN_COUNTS: dict[str, int] = {}


class KeycloakOidcSecurityService:
    """Enforces Keycloak 26.x OAuth 2.1, PKCE S256, WebAuthn Passkey ACR, and anti-replay invariants."""

    def __init__(
        self,
        *,
        expected_issuer: str = "https://sso.ssra.gov.ss/realms/ssra",
        allowed_idp_aliases: frozenset[str] = ALLOWED_IDP_ALIASES,
        enabled_client_ids: frozenset[str] = REQUIRED_KEYCLOAK_CLIENTS,
        replay_store: SecurityReplayStore | None = None,
    ) -> None:
        """Initialise the Keycloak OIDC security service with JTI replay, enabled clients, and WebAuthn signCount trackers."""
        self.expected_issuer = expected_issuer
        self.allowed_idp_aliases = allowed_idp_aliases
        self.enabled_client_ids = enabled_client_ids
        self._jti_lock = threading.Lock()
        self._consumed_jtis: dict[str, datetime] = {}
        self._par_requests: dict[str, ParRequestRecord] = {}
        self._webauthn_sign_counts = _SHARED_WEBAUTHN_SIGN_COUNTS
        self._replay_store = replay_store

    def verify_webauthn_sign_count(
        self,
        credential_id: str,
        new_sign_count: int,
        *,
        user_verified: bool,
    ) -> int:
        """Enforce W3C WebAuthn Level 3 (§7.2) user verification (uv) and atomic monotonic signCount clone detection."""
        if not user_verified:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "WebAuthn passkey assertion requires user_verified=True (uv flag)",
                status_code=403,
            )
        if self._replay_store is not None:
            return self._replay_store.advance_monotonic_counter(
                "webauthn_sign_count", credential_id, new_sign_count
            )
        with _WEBAUTHN_SIGN_COUNT_LOCK:
            prev = self._webauthn_sign_counts.get(credential_id)
            if prev is not None and (new_sign_count <= prev and (prev > 0 or new_sign_count > 0)):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"WebAuthn passkey clone or replay detected for credential '{credential_id}' (signCount {new_sign_count} <= {prev})",
                    status_code=403,
                )
            self._webauthn_sign_counts[credential_id] = max(0, new_sign_count)
            return self._webauthn_sign_counts[credential_id]

    @staticmethod
    def compute_pkce_s256_challenge(code_verifier: str) -> str:
        if len(code_verifier) < 43 or len(code_verifier) > 128:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "PKCE code_verifier must be 43..128 characters per RFC 7636",
                status_code=400,
            )
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        return b64url_encode(digest)

    def verify_pkce_and_client_bound_code(
        self,
        *,
        code_verifier: str,
        stored_code_challenge: str,
        code_challenge_method: str,
        bound_client_id: str,
        requesting_client_id: str,
    ) -> bool:
        """Mitigate CVE-2026-16089 (authorization code client retargeting) and enforce PKCE S256."""
        if code_challenge_method != "S256":
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "OAuth 2.1 requires PKCE code_challenge_method='S256'",
                status_code=400,
            )
        if not hmac.compare_digest(bound_client_id, requesting_client_id):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Authorization code client_id mismatch blocked (CVE-2026-16089)",
                status_code=403,
            )
        computed = self.compute_pkce_s256_challenge(code_verifier)
        if not hmac.compare_digest(computed, stored_code_challenge):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "PKCE S256 code_verifier mismatch",
                status_code=401,
            )
        return True

    def consume_single_use_jti(
        self,
        jti: str,
        *,
        exp: datetime | None = None,
        now: datetime | None = None,
    ) -> None:
        """Atomically consume single-use refresh or WebAuthn action token jti, purging only expired entries and failing closed at capacity."""
        current = now or utc_now()
        if self._replay_store is not None:
            expires_at = exp or (current + timedelta(seconds=DEFAULT_JTI_TTL_SECONDS))
            ttl_sec = ceil_ttl_seconds(expires_at, current)
            if not self._replay_store.consume_single_use("oidc_jti", jti, ttl_sec, now=current):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"Replay of single-use token jti '{jti}' blocked",
                    status_code=401,
                )
            return
        with self._jti_lock:
            expired = [k for k, expires_at in self._consumed_jtis.items() if current > expires_at]
            for k in expired:
                self._consumed_jtis.pop(k, None)

            if jti in self._consumed_jtis:
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"Replay of single-use token jti '{jti}' blocked",
                    status_code=401,
                )
            if len(self._consumed_jtis) >= MAX_CONSUMED_JTIS:
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    f"Single-use JTI replay cache capacity ({MAX_CONSUMED_JTIS}) saturated with unexpired tokens",
                    status_code=429,
                )
            self._consumed_jtis[jti] = exp or (current + timedelta(seconds=DEFAULT_JTI_TTL_SECONDS))

    def validate_keycloak_oidc_claims(
        self,
        claims: KeycloakOidcClaims,
        *,
        expected_audience: str,
        expected_azp: str,
        require_passkey: bool = False,
    ) -> KeycloakOidcClaims:
        """Validate issuer, audience (CVE-2026-37979), active IdP (CVE-2026-3009), and WebAuthn alg (CVE-2026-8830)."""
        if claims.iss != self.expected_issuer:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Untrusted Keycloak issuer '{claims.iss}'",
                status_code=401,
            )
        if claims.aud != expected_audience or claims.azp != expected_azp:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Keycloak audience or azp mismatch blocked (CVE-2026-37979)",
                status_code=403,
            )
        if claims.aud not in self.enabled_client_ids or claims.azp not in self.enabled_client_ids:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Token exchange or authentication targeting a disabled/unregistered client blocked (CVE-2026-93999)",
                status_code=403,
            )
        if claims.idp not in self.allowed_idp_aliases:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Disabled or unapproved identity provider '{claims.idp}' blocked (CVE-2026-3009)",
                status_code=403,
            )
        if utc_now() > claims.exp:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Keycloak OIDC token expired",
                status_code=401,
            )
        if require_passkey:
            if claims.acr != "urn:ssra:acr:passkey":
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "Staff console requires hardware-backed passkey ACR ('urn:ssra:acr:passkey')",
                    status_code=403,
                )
            if not claims.webauthn_alg or claims.webauthn_alg not in ALLOWED_WEBAUTHN_ALGORITHMS:
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"Non-compliant WebAuthn algorithm '{claims.webauthn_alg}' rejected (CVE-2026-8830)",
                    status_code=403,
                )
        return claims

    def verify_dpop_proof(
        self,
        proof: DpopProofClaims,
        *,
        expected_htm: str,
        expected_htu: str,
        expected_cnf_jkt: str,
        bound_access_token: str | None = None,
        max_clock_skew_seconds: int = 120,
        now: datetime | None = None,
    ) -> DpopProofClaims:
        """Verify an RFC 9449 §4.2 DPoP proof (`htm`, `htu`, `iat` freshness, single-use `jti`, `ath`, and `cnf_jkt`)."""
        current = now or utc_now()
        clean_htu = _canonicalize_htu(expected_htu)
        proof_htu = _canonicalize_htu(proof.htu)
        if proof.htm.upper() != expected_htm.upper() or proof_htu != clean_htu:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "RFC 9449 DPoP proof htm or htu mismatch",
                status_code=401,
            )
        age_seconds = abs((current - proof.iat).total_seconds())
        if age_seconds > max_clock_skew_seconds:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"RFC 9449 DPoP proof iat outside {max_clock_skew_seconds}s freshness window",
                status_code=401,
            )
        if not hmac.compare_digest(proof.cnf_jkt, expected_cnf_jkt):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "RFC 9449 DPoP proof JWK thumbprint (cnf_jkt) mismatch",
                status_code=403,
            )
        if bound_access_token is not None:
            try:
                tok_ascii = bound_access_token.encode("ascii")
            except UnicodeEncodeError as exc:
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "Bound access token must be ASCII for RFC 9449 ath calculation",
                    status_code=401,
                ) from exc
            expected_ath = b64url_encode(hashlib.sha256(tok_ascii).digest())
            if (
                not proof.ath
                or not proof.ath.isascii()
                or not hmac.compare_digest(proof.ath, expected_ath)
            ):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "RFC 9449 DPoP proof access-token hash (ath) mismatch",
                    status_code=401,
                )
        self.consume_single_use_jti(
            proof.jti,
            exp=max(current, proof.iat) + timedelta(seconds=max_clock_skew_seconds),
            now=current,
        )
        return proof

    def verify_dpop_proof_jwt(
        self,
        proof_jwt: str,
        *,
        expected_htm: str,
        expected_htu: str,
        bound_access_token: str | None = None,
        expected_cnf_jkt: str | None = None,
        max_clock_skew_seconds: int = 120,
        now: datetime | None = None,
    ) -> DpopProofClaims:
        """Verify a compact RFC 9449 §4.2/§4.3 DPoP JWS proof header, asymmetric signature, JWK thumbprint, and claims."""
        raw = proof_jwt.strip()
        parts = raw.split(".")
        if not raw or len(raw) > _MAX_DPOP_PROOF_BYTES or len(parts) != 3:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Malformed RFC 9449 DPoP proof JWT",
                status_code=401,
            )
        header_b64, payload_b64, sig_b64 = parts
        try:
            header = json.loads(b64url_decode_strict(header_b64).decode("utf-8"))
            payload = json.loads(b64url_decode_strict(payload_b64).decode("utf-8"))
            sig_bytes = b64url_decode_strict(sig_b64)
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Malformed RFC 9449 DPoP proof encoding",
                status_code=401,
            ) from exc
        if not isinstance(header, dict) or not isinstance(payload, dict):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Malformed RFC 9449 DPoP proof JSON objects",
                status_code=401,
            )
        typ = str(header.get("typ") or "").split(";", 1)[0].strip().lower()
        alg = str(header.get("alg") or "")
        jwk = header.get("jwk")
        if (
            "crit" in header
            or "b64" in header
            or typ != "dpop+jwt"
            or alg not in ALLOWED_JWT_SIGNING_ALGORITHMS
            or not isinstance(jwk, dict)
        ):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "RFC 9449 DPoP proof header must specify typ='dpop+jwt', asymmetric alg, and public jwk without unsupported extensions",
                status_code=401,
            )
        cnf_jkt = compute_jwk_thumbprint(jwk)
        _verify_dpop_jws_signature(
            alg=alg,
            jwk=jwk,
            signing_input=f"{header_b64}.{payload_b64}".encode("ascii"),
            signature=sig_bytes,
        )
        raw_jti = payload.get("jti")
        raw_htm = payload.get("htm")
        raw_htu = payload.get("htu")
        raw_ath = payload.get("ath")
        raw_iat = payload.get("iat")
        if (
            not isinstance(raw_jti, str)
            or not isinstance(raw_htm, str)
            or not isinstance(raw_htu, str)
            or (raw_ath is not None and (not isinstance(raw_ath, str) or not raw_ath.isascii()))
            or isinstance(raw_iat, bool)
            or not isinstance(raw_iat, (int, float))
        ):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "RFC 9449 DPoP proof claims must have valid JSON types",
                status_code=401,
            )
        try:
            iat_float = float(raw_iat)
            if not math.isfinite(iat_float):
                raise ValueError("non-finite iat")
            claims = DpopProofClaims(
                jti=raw_jti,
                htm=raw_htm,
                htu=raw_htu,
                iat=datetime.fromtimestamp(iat_float, tz=UTC),
                ath=raw_ath,
                cnf_jkt=cnf_jkt,
            )
        except (ValidationError, OverflowError, OSError, ValueError) as exc:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "RFC 9449 DPoP proof claims invalid",
                status_code=401,
            ) from exc
        return self.verify_dpop_proof(
            claims,
            expected_htm=expected_htm,
            expected_htu=expected_htu,
            expected_cnf_jkt=expected_cnf_jkt if expected_cnf_jkt is not None else cnf_jkt,
            bound_access_token=bound_access_token,
            max_clock_skew_seconds=max_clock_skew_seconds,
            now=now,
        )

    def validate_backchannel_logout_token(
        self,
        logout_claims: BackchannelLogoutClaims,
        *,
        expected_audience: str,
        max_clock_skew_seconds: int = 120,
        now: datetime | None = None,
    ) -> BackchannelLogoutClaims:
        """Validate an OIDC Back-Channel Logout 1.0 (§2.4 & §2.6) token and consume its `jti` until `exp`."""
        current = now or utc_now()
        iat_fresh = abs((current - logout_claims.iat).total_seconds()) <= max_clock_skew_seconds
        valid_bcl = (
            logout_claims.jwt_alg in ALLOWED_JWT_SIGNING_ALGORITHMS
            and logout_claims.iss == self.expected_issuer
            and logout_claims.aud == expected_audience
            and logout_claims.aud in self.enabled_client_ids
            and logout_claims.nonce is None
            and current <= logout_claims.exp
            and iat_fresh
            and "http://schemas.openid.net/event/backchannel-logout" in logout_claims.events
            and bool(logout_claims.sid or logout_claims.sub)
        )
        if not valid_bcl:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "Invalid OIDC Back-Channel Logout token claims (OIDC Back-Channel Logout 1.0 §2.4 / CVE-2026-18569)",
                status_code=400,
            )
        self.consume_single_use_jti(logout_claims.jti, exp=logout_claims.exp, now=current)
        return logout_claims

    def issue_and_bind_par_request_uri(
        self,
        *,
        realm: str,
        client_id: str,
        code_challenge_s256: str,
        ttl_seconds: int = 60,
        now: datetime | None = None,
    ) -> ParRequestRecord:
        """Mint an RFC 9126 PAR `request_uri` bound to `(realm, client_id, code_challenge_s256)` (`#50135`)."""
        current = now or utc_now()
        req_uri = f"urn:ietf:params:oauth:request_uri:{new_id('par')}"
        rec = ParRequestRecord(
            request_uri=req_uri,
            realm=realm,
            client_id=client_id,
            code_challenge_s256=code_challenge_s256,
            expires_at=current + timedelta(seconds=ttl_seconds),
        )
        if self._replay_store is not None:
            self._replay_store.store_once(
                "par_uri", req_uri, rec.model_dump_json(), max(1, ttl_seconds), now=current
            )
            return rec
        for k in [k for k, r in self._par_requests.items() if current > r.expires_at]:
            self._par_requests.pop(k, None)
        if len(self._par_requests) >= MAX_CONSUMED_JTIS:
            raise SSRAError(
                McpErrorCode.RATE_LIMITED,
                f"PAR request_uri cache capacity ({MAX_CONSUMED_JTIS}) saturated with unexpired requests",
                status_code=429,
            )
        self._par_requests[req_uri] = rec
        return rec

    def consume_par_request_uri(
        self,
        request_uri: str,
        *,
        realm: str,
        client_id: str,
        prompt: str | None = None,
        now: datetime | None = None,
    ) -> ParRequestRecord:
        """Atomically consume a single-use PAR `request_uri`, blocking cross-realm/client reuse (`#50135`) and `prompt=none` bypass (`CVE-2026-96446`)."""
        current = now or utc_now()
        if self._replay_store is not None:
            raw_rec = self._replay_store.pop_once("par_uri", request_uri, now=current)
            try:
                rec = ParRequestRecord.model_validate_json(raw_rec) if raw_rec is not None else None
            except ValidationError:
                rec = None
        else:
            rec = self._par_requests.pop(request_uri, None)
        is_valid = (
            rec is not None
            and rec.realm == realm
            and rec.client_id == client_id
            and current <= rec.expires_at
            and (prompt or "").strip().lower() != "none"
        )
        if not is_valid or rec is None:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "RFC 9126 PAR request_uri invalid, expired, replayed, or prompt=none bypass blocked (CVE-2026-96446)",
                status_code=400,
            )
        return rec

    def validate_token_exchange_delegation(
        self,
        *,
        subject_sub: str,
        actor_sub: str,
        audience: str,
        cnf_jkt: str | None,
    ) -> dict[str, str]:
        """Validate RFC 8693 token-exchange delegation (`#52691`), active audience (`CVE-2026-93999`), and sender constraint (`CVE-2026-97846`)."""
        delegation_ok = (
            bool(subject_sub.strip())
            and actor_sub in ALLOWED_TOKEN_EXCHANGE_ACTORS
            and audience in self.enabled_client_ids
            and bool(cnf_jkt and len(cnf_jkt.strip()) >= 8)
        )
        if not delegation_ok or cnf_jkt is None:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Token exchange delegation rejected: requires allowlisted actor (#52691), enabled audience (CVE-2026-93999), and DPoP cnf_jkt binding (CVE-2026-97846)",
                status_code=403,
            )
        return {
            "sub": subject_sub.strip(),
            "act": actor_sub,
            "aud": audience,
            "cnf_jkt": cnf_jkt.strip(),
        }
