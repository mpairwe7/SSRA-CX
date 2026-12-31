"""A synthetic identity provider for tests. No service has one: who issues the token is OQ-005."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from ssra_security.base64url import b64url_encode

ISSUER = "https://idp.test.invalid"
AUDIENCE = "ssra-agent-runtime"


def encode_part(value: object) -> str:
    return b64url_encode(json.dumps(value).encode())


class SyntheticIssuer:
    """Signs identity tokens with one key, and lets a test change any header or claim."""

    def __init__(self, *, kid: str = "k1", alg: str = "EdDSA") -> None:
        self.kid = kid
        self.alg = alg
        self._ed25519 = ed25519.Ed25519PrivateKey.generate()
        self._p256 = ec.generate_private_key(ec.SECP256R1())

    def jwk(self) -> dict[str, Any]:
        if self.alg == "EdDSA":
            raw = self._ed25519.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
            return {"kty": "OKP", "crv": "Ed25519", "kid": self.kid, "x": b64url_encode(raw)}
        point = self._p256.public_key().public_numbers()
        x, y = (b64url_encode(n.to_bytes(32, "big")) for n in (point.x, point.y))
        return {"kty": "EC", "crv": "P-256", "kid": self.kid, "x": x, "y": y}

    def sign(self, signing_input: str) -> bytes:
        if self.alg == "EdDSA":
            return self._ed25519.sign(signing_input.encode())
        der = self._p256.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")

    def token(self, *, header: dict[str, Any] | None = None, **claims: Any) -> str:
        """Sign a valid token. A claim or header field given as `None` is left out."""
        now = int(time.time())
        all_claims: dict[str, Any] = {
            "iss": ISSUER,
            "sub": "sub_owner",
            "aud": AUDIENCE,
            "acr": "T1_TIN_BOUND",
            "auth_time": now,
            "thread_id": "thr_owner_1",
            "iat": now,
            "exp": now + 300,
            "jti": "jti_synthetic_1",
            **claims,
        }
        all_headers: dict[str, Any] = {"alg": self.alg, "kid": self.kid, **(header or {})}
        parts = [
            encode_part({k: v for k, v in part.items() if v is not None})
            for part in (all_headers, all_claims)
        ]
        signing_input = ".".join(parts)
        return f"{signing_input}.{b64url_encode(self.sign(signing_input))}"


def write_jwks(path: Path, *keys: dict[str, Any]) -> Path:
    path.write_text(json.dumps({"keys": list(keys)}), encoding="utf-8")
    return path
