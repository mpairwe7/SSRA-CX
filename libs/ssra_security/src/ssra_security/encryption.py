"""OpenBao Transit column-level encryption client, multi-version keyring & re-wrapping (Section 12.3).

Encrypts sensitive fields (such as bound TINs or phone numbers in identity_link) using
OpenBao Transit (`vault:v<key_version>:<payload>`) so plaintext PII is never stored at rest,
and supports zero-downtime key rotation (`rewrap_ciphertext`).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import unicodedata
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from ssra_core import McpErrorCode, SSRAError

from ssra_security.readiness import (
    is_allowed_sovereign_host,
    read_secret_file,
    resolve_runtime_secret,
)

_ENVELOPE_RE = re.compile(r"^vault:v(\d+):(.+)$")
_ARABIC_INDIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_GCM_NONCE_LEN = 12
_GCM_MIN_CT_AND_TAG_LEN = 16


def _derive_subkey(master_material: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master_material)


class OpenBaoTransitEncryptor:
    """Envelope encryptor compatible with OpenBao Transit `vault:v<N>:...` wire format and key rotation."""

    def __init__(
        self,
        master_key_material: str | None = None,
        key_version: int = 1,
        *,
        previous_keys: dict[int, str] | None = None,
    ) -> None:
        seed = resolve_runtime_secret(
            explicit_secret=master_key_material,
            env_var="SSRA_OPENBAO_TRANSIT_KEY",
            file_env_var="SSRA_OPENBAO_TRANSIT_KEY_FILE",
            dev_fallback="ssra-openbao-transit-dev-key",
        ).encode("utf-8")
        self._key = _derive_subkey(seed, b"ssra-openbao-aes256gcm-v1")
        self._blind_index_key = _derive_subkey(seed, b"ssra-openbao-blind-index-v1")
        self._key_version = key_version
        self._keyring: dict[int, AESGCM] = {key_version: AESGCM(self._key)}
        self._legacy_keyring: dict[int, AESGCM] = {
            key_version: AESGCM(hashlib.sha256(seed).digest())
        }
        if previous_keys:
            for ver, mat in previous_keys.items():
                mat_bytes = mat.encode("utf-8")
                self._keyring[int(ver)] = AESGCM(
                    _derive_subkey(mat_bytes, b"ssra-openbao-aes256gcm-v1")
                )
                self._legacy_keyring[int(ver)] = AESGCM(hashlib.sha256(mat_bytes).digest())

    def encrypt_field(self, plaintext: str, *, context: str = "ssra-identity-link") -> str:
        nonce = os.urandom(_GCM_NONCE_LEN)
        aad = context.encode("utf-8")
        ct = self._keyring[self._key_version].encrypt(nonce, plaintext.encode("utf-8"), aad)
        b64 = base64.urlsafe_b64encode(nonce + ct).decode("ascii")
        return f"vault:v{self._key_version}:{b64}"

    def decrypt_field(self, ciphertext: str, *, context: str = "ssra-identity-link") -> str:
        match = _ENVELOPE_RE.match(ciphertext)
        if not match:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "Invalid OpenBao transit ciphertext envelope prefix",
                status_code=400,
            )
        ver = int(match.group(1))
        b64 = match.group(2)
        cipher = self._keyring.get(ver)
        if cipher is None:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                f"Unknown OpenBao transit key version 'v{ver}'",
                status_code=400,
            )
        try:
            raw = base64.urlsafe_b64decode(b64.encode("ascii"))
            if len(raw) < _GCM_NONCE_LEN + _GCM_MIN_CT_AND_TAG_LEN:
                raise ValueError("Truncated AES-GCM payload")
            nonce, ct = raw[:_GCM_NONCE_LEN], raw[_GCM_NONCE_LEN:]
            aad = context.encode("utf-8")
            try:
                pt = cipher.decrypt(nonce, ct, aad)
            except Exception:
                legacy_cipher = self._legacy_keyring.get(ver)
                if legacy_cipher is None:
                    raise
                pt = legacy_cipher.decrypt(nonce, ct, aad)
            return pt.decode("utf-8")
        except Exception as exc:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "OpenBao transit decryption failed (invalid AAD context or tampered ciphertext)",
                status_code=403,
            ) from exc

    def rewrap_ciphertext(self, ciphertext: str, *, context: str = "ssra-identity-link") -> str:
        """Re-encrypt a ciphertext from an older key version under the active key version."""
        pt = self.decrypt_field(ciphertext, context=context)
        return self.encrypt_field(pt, context=context)

    def blind_index(self, plaintext: str) -> str:
        """Compute a domain-separated HMAC-SHA256 blind index normalizing Arabic-Indic digits."""
        normalised = (
            unicodedata.normalize("NFKC", plaintext).translate(_ARABIC_INDIC_DIGITS).strip()
        )
        return hmac.new(self._blind_index_key, normalised.encode("utf-8"), "sha256").hexdigest()


class OpenBaoTransitPort(Protocol):
    def encrypt_field(self, plaintext: str, *, context: str = "ssra-identity-link") -> str: ...
    def decrypt_field(self, ciphertext: str, *, context: str = "ssra-identity-link") -> str: ...
    def rewrap_ciphertext(self, ciphertext: str, *, context: str = "ssra-identity-link") -> str: ...
    def blind_index(self, plaintext: str) -> str: ...


class HttpOpenBaoTransitAdapter:
    """OpenBao Transit HTTP client enforcing sovereign-host validation and token-file auth."""

    def __init__(
        self,
        *,
        addr: str | None = None,
        token: str | None = None,
        key_name: str = "ssra-pii-tin",
        mount: str = "transit",
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        raw_addr = (addr or os.environ.get("OPENBAO_ADDR") or "").strip().rstrip("/")
        parsed = urlparse(raw_addr)
        if parsed.scheme not in {"http", "https"} or not is_allowed_sovereign_host(
            parsed.hostname, allow_host_docker_internal=False
        ):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "OPENBAO_ADDR must be an http/https sovereign endpoint",
                status_code=403,
            )
        raw_tok = (token or os.environ.get("OPENBAO_TOKEN") or "").strip()
        if not raw_tok:
            tok_file = (os.environ.get("OPENBAO_TOKEN_FILE") or "").strip()
            raw_tok = read_secret_file(tok_file) if tok_file else ""
        if not raw_tok:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "OPENBAO_TOKEN or OPENBAO_TOKEN_FILE is required for HttpOpenBaoTransitAdapter",
                status_code=401,
            )
        self._base_url = raw_addr
        self._token = raw_tok
        self._key_name = key_name
        self._mount = mount.strip("/")
        self._transport = transport
        self._timeout = timeout_seconds

    def _post(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base_url}/v1/{self._mount}/{action}/{self._key_name}"
        with httpx.Client(trust_env=False, timeout=self._timeout, transport=self._transport) as cli:
            resp = cli.post(url, json=payload, headers={"X-Vault-Token": self._token})
        if resp.status_code != 200:
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                f"OpenBao transit {action} failed with HTTP {resp.status_code}",
                status_code=503,
            )
        data = resp.json()
        inner = data.get("data") if isinstance(data, dict) else None
        if not isinstance(inner, dict):
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "OpenBao transit returned malformed payload",
                status_code=503,
            )
        return inner

    def encrypt_field(self, plaintext: str, *, context: str = "ssra-identity-link") -> str:
        res = self._post(
            "encrypt",
            {
                "plaintext": base64.b64encode(plaintext.encode("utf-8")).decode("ascii"),
                "context": base64.b64encode(context.encode("utf-8")).decode("ascii"),
            },
        )
        return str(res["ciphertext"])

    def decrypt_field(self, ciphertext: str, *, context: str = "ssra-identity-link") -> str:
        res = self._post(
            "decrypt",
            {
                "ciphertext": ciphertext,
                "context": base64.b64encode(context.encode("utf-8")).decode("ascii"),
            },
        )
        return base64.b64decode(str(res["plaintext"]).encode("ascii")).decode("utf-8")

    def rewrap_ciphertext(self, ciphertext: str, *, context: str = "ssra-identity-link") -> str:
        res = self._post(
            "rewrap",
            {
                "ciphertext": ciphertext,
                "context": base64.b64encode(context.encode("utf-8")).decode("ascii"),
            },
        )
        return str(res["ciphertext"])

    def blind_index(self, plaintext: str) -> str:
        normalised = (
            unicodedata.normalize("NFKC", plaintext).translate(_ARABIC_INDIC_DIGITS).strip()
        )
        res = self._post(
            "hmac",
            {
                "input": base64.b64encode(normalised.encode("utf-8")).decode("ascii"),
            },
        )
        return str(res["hmac"])
