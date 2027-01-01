"""Signing keys and token lifetimes of the reference mode."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta

import pytest
from ssra_core import AuthLevel, RiskTier, SSRAError, utc_now
from ssra_security import (
    ActorClaim,
    ConfirmationTokenManager,
    SubjectTokenClaims,
    TokenExchangeService,
)
from ssra_security import auth as auth_module

_AUDIENCE = "mcp-ledger"
_TEST_KEY = "k" * 32


@pytest.fixture(autouse=True)
def _reference_mode_without_keys(  # pyright: ignore[reportUnusedFunction]
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    for name in (
        "SSRA_ENV",
        "APP_ENV",
        "SSRA_TOKEN_EXCHANGE_SECRET",
        "SSRA_TOKEN_EXCHANGE_SECRET_FILE",
        "SSRA_CONFIRM_HMAC_SECRET",
        "SSRA_CONFIRM_HMAC_SECRET_FILE",
    ):
        monkeypatch.delenv(name, raising=False)


def _mint(service: TokenExchangeService) -> str:
    return service.mint_exchanged_token(
        audience=_AUDIENCE, auth_level=AuthLevel.T1_TIN_BOUND, subject_ref="sub_taxpayer_01"
    )


def _verify(service: TokenExchangeService, token: str) -> SubjectTokenClaims:
    return service.verify_exchanged_token(
        token, expected_audience=_AUDIENCE, required_tier=RiskTier.T1
    )


def _signed(*, iat: datetime | None, exp: datetime) -> str:
    claims = SubjectTokenClaims(
        aud=_AUDIENCE,
        scope="mcp:ledger:read",
        sub="sub_taxpayer_01",
        act=ActorClaim(sub="ssra-agent-runtime"),
        auth_level=AuthLevel.T1_TIN_BOUND,
        iat=iat,
        exp=exp,
    )
    payload = claims.model_dump_json(exclude_none=True)
    tag = hmac.new(_TEST_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{tag}"


def test_reference_mode_refuses_an_exchanged_token_signed_with_a_text_from_the_source() -> None:
    forged = _mint(TokenExchangeService(signing_secret="ssra-dev-hmac-key"))
    with pytest.raises(SSRAError, match="Invalid token signature") as refused:
        _verify(TokenExchangeService(), forged)
    assert refused.value.status_code == 401


def test_reference_mode_refuses_a_confirmation_signed_with_a_text_from_the_source() -> None:
    forged = ConfirmationTokenManager(signing_secret="ssra-dev-confirm-hmac-key").issue_token(
        conversation_id="thr_1", tool_name="t", arguments={}, subject_ref=None
    )
    assert ConfirmationTokenManager().get_record(forged.token) is None


def test_instances_in_one_process_accept_each_others_tokens() -> None:
    assert _verify(TokenExchangeService(), _mint(TokenExchangeService())).sub == "sub_taxpayer_01"
    issued = ConfirmationTokenManager().issue_token(
        conversation_id="thr_1", tool_name="t", arguments={}, subject_ref=None
    )
    assert ConfirmationTokenManager().get_record(issued.token) is not None


def test_a_token_carries_its_issue_time_and_the_longest_allowed_lifetime() -> None:
    service = TokenExchangeService()
    claims = _verify(service, _mint(service))
    assert claims.iat is not None
    assert claims.exp - claims.iat == timedelta(seconds=auth_module.MAX_EXCHANGED_TOKEN_TTL_SECONDS)


def test_mint_refuses_a_lifetime_beyond_the_limit() -> None:
    with pytest.raises(ValueError, match="ttl_seconds"):
        TokenExchangeService().mint_exchanged_token(
            audience=_AUDIENCE, auth_level=AuthLevel.ANONYMOUS, ttl_seconds=61
        )


@pytest.mark.parametrize(
    ("issued_after", "expires_after"),
    [
        pytest.param(0, 10 * 365 * 86400, id="ten years"),
        pytest.param(0, 61, id="one second too long"),
        pytest.param(3600, 3660, id="issued in the future"),
        pytest.param(None, 60, id="no issue time"),
    ],
)
def test_verify_refuses_an_unbounded_or_undated_token(
    issued_after: int | None, expires_after: int
) -> None:
    now = utc_now()
    token = _signed(
        iat=None if issued_after is None else now + timedelta(seconds=issued_after),
        exp=now + timedelta(seconds=expires_after),
    )
    with pytest.raises(SSRAError, match="lifetime") as refused:
        _verify(TokenExchangeService(signing_secret=_TEST_KEY), token)
    assert refused.value.status_code == 401


@pytest.mark.parametrize("issued_after", [0, 60])
def test_verify_accepts_a_normal_token_and_a_slightly_fast_clock(issued_after: int) -> None:
    issued = utc_now() + timedelta(seconds=issued_after)
    token = _signed(iat=issued, exp=issued + timedelta(seconds=60))
    assert _verify(TokenExchangeService(signing_secret=_TEST_KEY), token).iat == issued
