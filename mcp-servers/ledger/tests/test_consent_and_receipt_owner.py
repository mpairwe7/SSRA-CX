"""A model argument decides neither who agreed to messages nor whose receipt is shown (ADR-051)."""

from __future__ import annotations

from typing import Any

import pytest
from ssra_core import AuthLevel, McpErrorCode, SSRAError
from ssra_mcp import StatelessMcpServer
from ssra_mcp_notifications.server import create_notifications_mcp_server
from ssra_mcp_payments_info.server import create_payments_info_mcp_server

AGREED = "sub_taxpayer_amina_01"
PAYER = "sub_taxpayer_deng_02"
REMINDER = {"template_id": "ssra_filing_reminder_v1", "channel": "whatsapp"}


def _call(
    server: StatelessMcpServer, tool: str, arguments: dict[str, Any], subject_ref: str
) -> dict[str, Any]:
    token = server.token_service.mint_exchanged_token(
        audience=server.audience,
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=subject_ref,
        conversation_id="thr_1",
    )
    controls: dict[str, Any] = {}
    if server.tools[tool].tier.value == "T2":
        confirmation = server.confirmation_manager.issue_token(
            conversation_id="thr_1", tool_name=tool, arguments=arguments, subject_ref=subject_ref
        )
        controls = {
            "confirmation_token": confirmation.token,
            "idempotency_key": confirmation.idempotency_key,
        }
    return server.handle_call_tool(
        tool_name=tool, arguments=arguments | controls, bearer_token=f"Bearer {token}"
    )["structuredContent"]


def _send(arguments: dict[str, Any], subject_ref: str) -> dict[str, Any]:
    server = create_notifications_mcp_server()
    return _call(server, "send_template_message", arguments, subject_ref)


def test_a_message_goes_only_to_who_agreed_on_that_channel() -> None:
    assert _send(REMINDER, AGREED)["template_id"] == REMINDER["template_id"]
    for arguments, subject_ref in ((REMINDER, PAYER), (REMINDER | {"channel": "sms"}, AGREED)):
        with pytest.raises(SSRAError) as refused:
            _send(arguments, subject_ref)
        assert refused.value.code == McpErrorCode.NOT_AUTHORIZED


@pytest.mark.parametrize(
    "extra", [{"consent_verified": True}, {"template_id": "free_text"}, {"channel": "fax"}]
)
def test_the_caller_cannot_claim_consent_or_choose_another_template(extra: dict[str, Any]) -> None:
    with pytest.raises(SSRAError) as refused:
        _send(REMINDER | extra, AGREED)
    assert refused.value.code == McpErrorCode.VALIDATION_FAILED


def test_without_an_approved_record_of_consents_nothing_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    monkeypatch.setenv("SSRA_TOKEN_EXCHANGE_SECRET", "t" * 32)
    monkeypatch.setenv("SSRA_CONFIRM_HMAC_SECRET", "c" * 32)
    with pytest.raises(SSRAError) as refused:
        _send(REMINDER, AGREED)
    assert refused.value.status_code == 503


def test_only_the_payer_sees_a_receipt() -> None:
    def read(receipt_ref: str, subject_ref: str) -> dict[str, Any]:
        answer = _call(
            create_payments_info_mcp_server(),
            "reconcile_payment_receipt",
            {"receipt_ref": receipt_ref},
            subject_ref,
        )
        assert receipt_ref in answer["record_id"]
        repeats_the_question = {"receipt_ref", "record_id", "as_of", "provenance"}
        return {k: v for k, v in answer.items() if k not in repeats_the_question}

    assert read("TSA-2026-8891", PAYER)["reconciliation_status"] != "NOT_FOUND"
    assert read("TSA-2026-8891", AGREED) == read("TSA-2026-0000", AGREED)
