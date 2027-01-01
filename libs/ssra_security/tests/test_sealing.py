"""A sealed text opens only here, only for an hour, and only unchanged (ADR-061)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from ssra_core import utc_now
from ssra_security import SealBrokenError, TextSealer, sealing
from ssra_security.base64url import b64url_decode_strict, b64url_encode

HOUR = timedelta(hours=1)
TEXT = b"Synthetic Trading Company of Juba " * 50


def sealer(purpose: bytes = b"test") -> TextSealer:
    return TextSealer(purpose, lifetime=HOUR)


def test_a_sealed_text_opens_where_it_was_made_and_shows_nothing() -> None:
    here = sealer()
    sealed = here.seal(TEXT)
    assert here.open(sealed) == TEXT
    assert here.open(here.seal(b"")) == b""
    assert sealed.replace("-", "a").replace("_", "a").isalnum()
    assert len(sealed) < len(TEXT), "it is compressed"
    assert b"Synthetic" not in b64url_decode_strict(sealed)
    assert here.seal(TEXT) != sealed, "two sealed texts never have the same nonce"


def test_another_process_cannot_open_it() -> None:
    with pytest.raises(SealBrokenError):
        sealer().open(sealer().seal(TEXT))


def test_the_same_key_opens_nothing_that_was_sealed_for_another_purpose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def same_key(bit_length: int) -> bytes:
        return bytes(bit_length // 8)

    monkeypatch.setattr(sealing.AESGCM, "generate_key", same_key)
    sealed = sealer().seal(TEXT)
    assert sealer().open(sealed) == TEXT, "the keys are the same"
    with pytest.raises(SealBrokenError):
        sealer(b"another purpose").open(sealed)


def test_one_changed_bit_anywhere_breaks_the_seal() -> None:
    here = sealer()
    raw = b64url_decode_strict(here.seal(b"a short text"))
    for place in range(len(raw)):
        changed = bytearray(raw)
        changed[place] ^= 1
        with pytest.raises(SealBrokenError):
            here.open(b64url_encode(bytes(changed)))


@pytest.mark.parametrize("text", ["", "a", "not base64url!", "AAAA", "A" * 600_000, "٣" * 40])
def test_what_is_no_sealed_text_breaks_the_seal(text: str) -> None:
    here = sealer()
    with pytest.raises(SealBrokenError) as broken:
        here.open(text)
    assert str(broken.value) in {"not a sealed text", "altered, or sealed elsewhere"}


def test_a_sealed_text_ends_after_its_lifetime(monkeypatch: pytest.MonkeyPatch) -> None:
    here = sealer()
    sealed = here.seal(TEXT)
    now = utc_now()
    monkeypatch.setattr(sealing, "utc_now", lambda: now + HOUR - timedelta(seconds=5))
    assert here.open(sealed) == TEXT
    monkeypatch.setattr(sealing, "utc_now", lambda: now + HOUR + timedelta(seconds=1))
    with pytest.raises(SealBrokenError):
        here.open(sealed)
