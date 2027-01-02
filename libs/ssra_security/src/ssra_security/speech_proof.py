"""A short-lived proof that this service has answered a text, so that it may be read aloud (ADR-0068).

The speech route would otherwise say anything in the voice of SSRA. The proof is a signature over the
exact text and its language. The service keeps no list of answers: a list would hold what people were
told, and anybody could ask it whether a text was said.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from ssra_core import LocaleCode, utc_now

from ssra_security.readiness import resolve_runtime_secret

SPEECH_PROOF_SECONDS = 600
_VERSION = "v1"
# Used only in reference mode without a configured secret: it lives in this process alone.
_PROCESS_SPEECH_KEY = secrets.token_urlsafe(48)


def _signature(text: str, locale: LocaleCode, ends_at: str) -> str:
    secret = resolve_runtime_secret(
        env_var="SSRA_CONFIRM_HMAC_SECRET",
        file_env_var="SSRA_CONFIRM_HMAC_SECRET_FILE",
        dev_fallback=_PROCESS_SPEECH_KEY,
    )
    # A key of its own, so that no signature of a confirmation counts here and the other way round.
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"ssra-speech-proof-v1"
    ).derive(secret.encode("utf-8"))
    message = "\n".join((_VERSION, ends_at, locale.value, text))
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_speech(text: str, locale: LocaleCode, *, now: datetime | None = None) -> str:
    """Return the proof that this service has answered exactly this text in this language."""
    ends_at = str(int((now or utc_now()).timestamp()) + SPEECH_PROOF_SECONDS)
    return f"{_VERSION}.{ends_at}.{_signature(text, locale, ends_at)}"


def is_signed_speech(
    text: str, locale: LocaleCode, proof: str | None, *, now: datetime | None = None
) -> bool:
    """Return whether the proof belongs to this text and language and has not ended."""
    version, _, rest = (proof or "").partition(".")
    ends_at, _, signature = rest.partition(".")
    if version != _VERSION or not (ends_at.isascii() and ends_at.isdigit()):
        return False
    if not hmac.compare_digest(
        signature.encode("utf-8"), _signature(text, locale, ends_at).encode("utf-8")
    ):
        return False
    return (now or utc_now()).timestamp() < int(ends_at)
