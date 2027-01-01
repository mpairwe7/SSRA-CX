"""Gives a text to a client for safekeeping, so that no server has to keep it (ADR-061).

The text is compressed and then sealed with AES-256-GCM. The key exists only in the memory of the process
that made it, so a sealed text is worthless after a restart, and everywhere else.
"""

from __future__ import annotations

import os
import zlib
from datetime import timedelta

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from ssra_core import utc_now

from ssra_security.base64url import b64url_decode_strict, b64url_encode

# A sealed text is the second in which it ends, the nonce, and the sealed bytes with their tag.
_END_BYTES = 8
_NONCE_BYTES = 12
_TAG_BYTES = 16


class SealBrokenError(ValueError):
    """A sealed text was altered, made by another process, or has ended. The reason is no secret."""


class TextSealer:
    """Seals texts for one purpose with a random key of its own."""

    def __init__(self, purpose: bytes, *, lifetime: timedelta) -> None:
        self._cipher = AESGCM(AESGCM.generate_key(bit_length=256))
        self._purpose = purpose
        self._lifetime = lifetime

    def seal(self, text: bytes) -> str:
        end = int((utc_now() + self._lifetime).timestamp()).to_bytes(_END_BYTES, "big")
        nonce = os.urandom(_NONCE_BYTES)
        sealed = self._cipher.encrypt(nonce, zlib.compress(text), self._purpose + end)
        return b64url_encode(end + nonce + sealed)

    def open(self, sealed: str) -> bytes:
        """Return the text, or raise `SealBrokenError`."""
        try:
            raw = b64url_decode_strict(sealed)
        except ValueError:
            raise SealBrokenError("not a sealed text") from None
        if len(raw) < _END_BYTES + _NONCE_BYTES + _TAG_BYTES:
            raise SealBrokenError("not a sealed text")
        end, nonce = raw[:_END_BYTES], raw[_END_BYTES : _END_BYTES + _NONCE_BYTES]
        try:
            text = self._cipher.decrypt(
                nonce, raw[_END_BYTES + _NONCE_BYTES :], self._purpose + end
            )
        except InvalidTag:
            raise SealBrokenError("altered, or sealed elsewhere") from None
        # Only what this process sealed gets here, so the end is its own and the text is not a bomb.
        if utc_now().timestamp() >= int.from_bytes(end, "big"):
            raise SealBrokenError("ended")
        return zlib.decompress(text)
