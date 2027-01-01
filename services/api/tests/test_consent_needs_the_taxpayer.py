"""Only a taxpayer who proves who they are can change their consents and preferences (ADR-052)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from identity_issuer import ISSUER, SyntheticIssuer, write_jwks
from ssra_api import create_api_app
from ssra_api.taxpayer_check import TaxpayerCheck
from ssra_security import CORE_API_AUDIENCE
from ssra_testing import AsgiTestClient

OWNER = "sub_owner"
CONSENT = {"subject_ref": OWNER, "channel": "sms", "purpose": "FILING_REMINDERS"}
REQUESTS: list[tuple[str, str, dict[str, Any] | None]] = [
    ("POST", "/v1/consent", CONSENT),
    ("PUT", f"/v1/consent/preferences/{OWNER}", {"preferred_locale": "ar"}),
    ("DELETE", f"/v1/consent/preferences/{OWNER}", None),
]


@pytest.fixture
def issuer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SyntheticIssuer:
    issuer = SyntheticIssuer()
    monkeypatch.setenv("SSRA_IDENTITY_ISSUER", ISSUER)
    monkeypatch.setenv(
        "SSRA_IDENTITY_JWKS_FILE", str(write_jwks(tmp_path / "keys.json", issuer.jwk()))
    )
    return issuer


@pytest.mark.parametrize(("method", "path", "body"), REQUESTS)
def test_only_the_taxpayer_can_change_their_record(
    method: str, path: str, body: dict[str, Any] | None, issuer: SyntheticIssuer
) -> None:
    app = create_api_app()
    client = AsgiTestClient(app)

    def status(token: str | None) -> int:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        return client.request(method, path, json=body, headers=headers).status_code

    own = issuer.token(sub=OWNER, aud=CORE_API_AUDIENCE)
    refused = {
        "NO_TOKEN": (None, 401),
        "SUBJECT": (issuer.token(sub="sub_other", aud=CORE_API_AUDIENCE), 403),
        "AUDIENCE": (issuer.token(sub=OWNER), 401),
        "SIGNATURE": (SyntheticIssuer().token(sub=OWNER, aud=CORE_API_AUDIENCE), 401),
    }
    for token, expected in refused.values():
        assert status(token) == expected
    recorded = app.state.taxpayer_check.audit_ledger.events
    assert [event.payload["reason_code"] for event in recorded] == list(refused)
    assert status(own) == 200


def test_the_subject_header_proves_nothing(issuer: SyntheticIssuer) -> None:
    response = AsgiTestClient(create_api_app()).post(
        "/v1/consent", json=CONSENT, headers={"X-SSRA-Subject-Ref": OWNER}
    )
    assert response.status_code == 401


def test_a_key_file_that_cannot_be_used_stops_the_start(
    issuer: SyntheticIssuer, tmp_path: Path
) -> None:
    (tmp_path / "keys.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="SSRA_IDENTITY_JWKS_FILE"):
        create_api_app()


def test_an_earlier_answer_is_repeated_only_while_the_token_is_good(
    issuer: SyntheticIssuer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_api_app()
    client = AsgiTestClient(app)
    token = issuer.token(sub=OWNER, aud=CORE_API_AUDIENCE)
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "retry-1"}
    replayed = [
        client.post("/v1/consent", json=CONSENT, headers=headers).headers["X-Idempotency-Replayed"]
        for _ in range(2)
    ]
    assert replayed == ["false", "true"]
    write_jwks(tmp_path / "keys.json", SyntheticIssuer().jwk())
    app.state.taxpayer_check = TaxpayerCheck()
    assert client.post("/v1/consent", json=CONSENT, headers=headers).status_code == 401
    assert len(app.state.taxpayer_check.audit_ledger.events) == 1


def test_a_finished_request_does_not_run_again_when_its_token_has_expired(
    issuer: SyntheticIssuer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This route does not check the token itself, so the check before the repetition has to refuse."""
    app = create_api_app()
    client = AsgiTestClient(app)
    token = issuer.token(sub=OWNER, aud=CORE_API_AUDIENCE)
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "retry-2"}
    body = {"channel": "web", "locale": "en"}
    first = client.post("/v1/conversations", json=body, headers=headers)
    assert first.status_code == 200, first.text
    write_jwks(tmp_path / "keys.json", SyntheticIssuer().jwk())
    app.state.taxpayer_check = TaxpayerCheck()
    again = client.post("/v1/conversations", json=body, headers=headers)
    assert again.status_code == 401
    assert again.json()["detail"] == "Sign in again to continue."
    (event,) = app.state.taxpayer_check.audit_ledger.events
    assert (event.payload or {})["stage"] == "repeated_answer"
