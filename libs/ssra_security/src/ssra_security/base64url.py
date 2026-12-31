"""Unpadded base64url (RFC 4648 §5, RFC 7515 §2) with one canonical text per byte string.

`base64.urlsafe_b64decode` skips characters outside the alphabet and ignores spare trailing bits, so
many different texts decode to the same bytes. That breaks any rule keyed on the text itself, such
as "this signed token was already used".
"""

from __future__ import annotations

import base64
import re

_B64URL_UNPADDED_RE = re.compile(r"[A-Za-z0-9_-]+")


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode_strict(segment: str) -> bytes:
    """Decode only the exact text `b64url_encode` produces; raise ValueError for anything else."""
    if not _B64URL_UNPADDED_RE.fullmatch(segment) or len(segment) % 4 == 1:
        raise ValueError("invalid base64url segment")
    decoded = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    if b64url_encode(decoded) != segment:
        raise ValueError("non-canonical base64url segment")
    return decoded
