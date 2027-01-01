"""The signed identity token: every way to hold a token that proves nothing ends in a refusal."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from identity_issuer import AUDIENCE, ISSUER, SyntheticIssuer, encode_part, write_jwks
from ssra_core import AuthLevel, SSRAError
from ssra_security import IdentityRefusedError, IdentityTokenVerifier
from ssra_security.base64url import b64url_encode

THREAD = "thr_owner_1"


@pytest.fixture
def issuer() -> SyntheticIssuer:
    return SyntheticIssuer()


@pytest.fixture
def verifier(tmp_path: Path, issuer: SyntheticIssuer) -> IdentityTokenVerifier:
    jwks = write_jwks(tmp_path / "jwks.json", issuer.jwk())
    return IdentityTokenVerifier(jwks_file=jwks, issuer=ISSUER, audience=AUDIENCE)


def refusal(verifier: IdentityTokenVerifier, token: str, thread_id: str | None = THREAD) -> str:
    with pytest.raises(IdentityRefusedError) as refused:
        verifier.verify(token, thread_id=thread_id)
    assert refused.value.status_code == 401
    # The caller learns nothing about the check that failed. The audit event has the code.
    assert refused.value.message == IdentityRefusedError("ANY").message
    return refused.value.reason_code


@pytest.mark.parametrize("alg", ("EdDSA", "ES256"))
def test_a_signed_token_proves_the_taxpayer_of_one_conversation(tmp_path: Path, alg: str) -> None:
    issuer = SyntheticIssuer(alg=alg)
    jwks = write_jwks(tmp_path / "jwks.json", issuer.jwk())
    verifier = IdentityTokenVerifier(jwks_file=jwks, issuer=ISSUER, audience=AUDIENCE)

    identity = verifier.verify(issuer.token(), thread_id=THREAD)

    assert (identity.subject_ref, identity.auth_level) == ("sub_owner", AuthLevel.T1_TIN_BOUND)
    assert identity.step_up_verified_at is None


def test_the_time_of_a_step_up_is_the_time_at_the_identity_provider(
    verifier: IdentityTokenVerifier, issuer: SyntheticIssuer
) -> None:
    signed_in = int(time.time()) - 200
    identity = verifier.verify(
        issuer.token(acr="T3_STEP_UP", auth_time=signed_in), thread_id=THREAD
    )
    assert identity.auth_level == AuthLevel.T3_STEP_UP
    assert identity.step_up_verified_at == datetime.fromtimestamp(signed_in, UTC)


@pytest.mark.parametrize(
    ("claims", "code"),
    (
        ({"iss": "https://other.test.invalid"}, "ISSUER"),
        ({"aud": "ssra-api"}, "AUDIENCE"),
        ({"aud": [AUDIENCE, "ssra-api"]}, "CLAIMS"),
        ({"thread_id": "thr_other"}, "THREAD"),
        ({"thread_id": None}, "CLAIMS"),
        ({"sub": None}, "CLAIMS"),
        ({"sub": ""}, "CLAIMS"),
        ({"sub": "sub owner\n"}, "CLAIMS"),
        ({"acr": "ANONYMOUS"}, "CLAIMS"),
        ({"acr": "OTP_PHONE"}, "CLAIMS"),
        ({"acr": "STAFF_PASSKEY"}, "CLAIMS"),
        ({"acr": None}, "CLAIMS"),
        ({"auth_time": None}, "CLAIMS"),
        ({"auth_time": -(10**20), "acr": "T3_STEP_UP"}, "CLAIMS"),
        ({"jti": None}, "CLAIMS"),
        ({"iat": None}, "CLAIMS"),
        ({"exp": None}, "CLAIMS"),
        ({"exp": True}, "CLAIMS"),
        ({"exp": "9999999999"}, "CLAIMS"),
    ),
)
def test_a_token_with_a_wrong_or_missing_claim_is_refused(
    verifier: IdentityTokenVerifier, issuer: SyntheticIssuer, claims: dict[str, Any], code: str
) -> None:
    assert refusal(verifier, issuer.token(**claims)) == code


@pytest.mark.parametrize(
    ("offsets", "code"),
    (
        ({"iat": -400, "exp": -100}, "EXPIRED"),
        ({"iat": 0, "exp": 301}, "LIFETIME"),
        ({"iat": 10, "exp": 5}, "LIFETIME"),
        ({"iat": 600, "exp": 700}, "ISSUED_LATER"),
        ({"auth_time": 600}, "ISSUED_LATER"),
    ),
)
def test_a_token_outside_its_time_is_refused(
    verifier: IdentityTokenVerifier, issuer: SyntheticIssuer, offsets: dict[str, int], code: str
) -> None:
    now = int(time.time())
    claims: dict[str, Any] = {name: now + offset for name, offset in offsets.items()}
    assert refusal(verifier, issuer.token(**claims)) == code


def test_a_token_for_no_conversation_check_still_needs_every_other_claim(
    verifier: IdentityTokenVerifier, issuer: SyntheticIssuer
) -> None:
    """The memory routes have no conversation, so they pass no thread id."""
    assert verifier.verify(issuer.token(), thread_id=None).subject_ref == "sub_owner"
    assert refusal(verifier, issuer.token(thread_id=None), thread_id=None) == "CLAIMS"


def test_a_key_that_the_token_names_itself_is_not_used(verifier: IdentityTokenVerifier) -> None:
    attacker = SyntheticIssuer(kid="k1")
    named = {"jwk": attacker.jwk(), "jku": "https://attacker.test.invalid/jwks.json"}
    assert refusal(verifier, attacker.token(header=named)) == "SIGNATURE"
    assert refusal(verifier, SyntheticIssuer(kid="k2").token()) == "UNKNOWN_KEY"
    assert refusal(verifier, attacker.token(header={"kid": None})) == "UNKNOWN_KEY"
    assert refusal(verifier, attacker.token(header={"kid": ["k1"]})) == "UNKNOWN_KEY"


@pytest.mark.parametrize("alg", ("none", "None", "", "HS256", "ES256", "RS256", None))
def test_only_the_algorithm_of_the_key_is_accepted(
    verifier: IdentityTokenVerifier, issuer: SyntheticIssuer, alg: str | None
) -> None:
    assert refusal(verifier, issuer.token(header={"alg": alg})) == "ALGORITHM"


def test_the_public_key_is_no_shared_secret(
    verifier: IdentityTokenVerifier, issuer: SyntheticIssuer
) -> None:
    claims = issuer.token().split(".")[1]
    signing_input = f"{encode_part({'alg': 'HS256', 'kid': 'k1'})}.{claims}"
    tag = hmac.new(issuer.jwk()["x"].encode(), signing_input.encode(), hashlib.sha256).digest()
    assert refusal(verifier, f"{signing_input}.{b64url_encode(tag)}") == "ALGORITHM"


def test_a_changed_or_broken_token_is_refused(
    verifier: IdentityTokenVerifier, issuer: SyntheticIssuer
) -> None:
    header, claims, signature = issuer.token().split(".")
    other_claims = issuer.token(sub="sub_victim").split(".")[1]
    assert refusal(verifier, f"{header}.{other_claims}.{signature}") == "SIGNATURE"
    assert refusal(verifier, f"{header}.{claims}.") == "MALFORMED"
    assert refusal(verifier, issuer.token(header={"crit": ["b64"], "b64": False})) == "MALFORMED"
    for broken in ("", "x", "a.b", "a.b.c.d", "é.é.é", f"{encode_part([])}.{claims}.{signature}"):
        assert refusal(verifier, broken) == "MALFORMED"
    assert refusal(verifier, "a" * 9000) == "MALFORMED"
    nested = b64url_encode(b"[" * 5000)
    assert refusal(verifier, f"{nested}.{claims}.{signature}") == "MALFORMED"


def test_a_removed_key_stops_working_without_a_restart(
    tmp_path: Path, issuer: SyntheticIssuer
) -> None:
    jwks = write_jwks(tmp_path / "jwks.json", issuer.jwk())
    verifier = IdentityTokenVerifier(jwks_file=jwks, issuer=ISSUER, audience=AUDIENCE)
    token = issuer.token()
    verifier.verify(token, thread_id=THREAD)

    successor = SyntheticIssuer(kid="k2")
    write_jwks(tmp_path / "next.json", successor.jwk())
    os.replace(tmp_path / "next.json", jwks)
    assert refusal(verifier, token) == "UNKNOWN_KEY"
    verifier.verify(successor.token(), thread_id=THREAD)

    jwks.write_text("{", encoding="utf-8")
    assert refusal(verifier, successor.token()) == "KEYS_UNAVAILABLE"
    jwks.unlink()
    assert refusal(verifier, successor.token()) == "KEYS_UNAVAILABLE"


@pytest.mark.parametrize(
    "change",
    (
        {"kid": None},
        {"kid": ""},
        {"kty": "oct", "k": "c2VjcmV0"},
        {"kty": "RSA"},
        {"crv": "Ed448"},
        {"x": "AA"},
        {"d": "AA"},
        {"alg": "ES256"},
        {"use": "enc"},
    ),
)
def test_a_key_file_with_an_unsuitable_key_stops_the_start(
    tmp_path: Path, issuer: SyntheticIssuer, change: dict[str, Any]
) -> None:
    key = {k: v for k, v in {**issuer.jwk(), **change}.items() if v is not None}
    jwks = write_jwks(tmp_path / "jwks.json", key)
    with pytest.raises(ValueError, match="SSRA_IDENTITY_JWKS_FILE") as error:
        IdentityTokenVerifier(jwks_file=jwks, issuer=ISSUER, audience=AUDIENCE)
    assert "c2VjcmV0" not in str(error.value)


def test_keys_for_other_uses_do_not_disturb(tmp_path: Path, issuer: SyntheticIssuer) -> None:
    """Keycloak, for example, lists an RSA key for encryption next to the ones for signatures."""
    for_encryption = {"kty": "RSA", "use": "enc", "alg": "RSA-OAEP", "kid": "k2", "n": "AQAB"}
    rsa = {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": "k3", "n": "AQAB", "e": "AQAB"}
    jwks = write_jwks(tmp_path / "jwks.json", for_encryption, issuer.jwk(), rsa)
    verifier = IdentityTokenVerifier(jwks_file=jwks, issuer=ISSUER, audience=AUDIENCE)
    assert verifier.verify(issuer.token(), thread_id=THREAD).subject_ref == "sub_owner"
    for kid in ("k2", "k3"):
        assert refusal(verifier, issuer.token(header={"kid": kid})) == "UNKNOWN_KEY"

    write_jwks(jwks, issuer.jwk(), rsa | {"d": "AQAB"})
    assert refusal(verifier, issuer.token()) == "KEYS_UNAVAILABLE", "it holds a private key"


def test_a_key_file_needs_one_key_for_each_name(tmp_path: Path, issuer: SyntheticIssuer) -> None:
    for keys in ((), (issuer.jwk(), SyntheticIssuer().jwk())):
        jwks = write_jwks(tmp_path / "jwks.json", *keys)
        with pytest.raises(ValueError, match="SSRA_IDENTITY_JWKS_FILE"):
            IdentityTokenVerifier(jwks_file=jwks, issuer=ISSUER, audience=AUDIENCE)
    (tmp_path / "jwks.json").write_text(json.dumps([issuer.jwk()]), encoding="utf-8")
    with pytest.raises(ValueError, match="SSRA_IDENTITY_JWKS_FILE"):
        IdentityTokenVerifier(jwks_file=tmp_path / "jwks.json", issuer=ISSUER, audience=AUDIENCE)


def test_the_settings_switch_the_check_on(tmp_path: Path, issuer: SyntheticIssuer) -> None:
    jwks = write_jwks(tmp_path / "jwks.json", issuer.jwk())
    env = {"SSRA_IDENTITY_JWKS_FILE": str(jwks), "SSRA_IDENTITY_ISSUER": ISSUER}
    verifier = IdentityTokenVerifier.from_env(AUDIENCE, env)
    assert verifier is not None
    assert verifier.verify(issuer.token(), thread_id=THREAD).subject_ref == "sub_owner"

    assert IdentityTokenVerifier.from_env(AUDIENCE, {}) is None
    for name in env:
        with pytest.raises(ValueError, match="SSRA_IDENTITY_ISSUER"):
            IdentityTokenVerifier.from_env(AUDIENCE, {name: env[name]})


def test_the_refusal_is_an_error_that_every_service_can_answer() -> None:
    assert isinstance(IdentityRefusedError("EXPIRED"), SSRAError)
    assert "EXPIRED" not in str(IdentityRefusedError("EXPIRED"))
