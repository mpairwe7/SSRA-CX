"""Full 12-Layer End-to-End Platform Integration Suite across Phases 0-4 (`evals/suites/test_full_platform_e2e.py`)."""

from __future__ import annotations

import json
import time

from ssra_api import create_api_app
from ssra_channel_gateway import (
    CHANNEL_PORT_REGISTRY,
    create_channel_gateway_app,
    get_channel_port,
)
from ssra_channel_gateway.main import signed_webhook_headers
from ssra_core import AuthLevel, ChannelName, ConversationEvent, LocaleCode
from ssra_runtime import create_runtime_app
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_security import (
    TokenExchangeService,
    format_audit_event_as_cef,
    format_audit_event_as_ocsf,
)
from ssra_testing import AsgiTestClient


def test_end_to_end_12_layer_omnichannel_lifecycle() -> None:
    """Verify end-to-end 12-layer omnichannel flow across channel-gateway, runtime, agentgateway, and API."""
    cgw_secret = "e2e-webhook-secret"
    cgw_client = AsgiTestClient(create_channel_gateway_app(webhook_secret=cgw_secret))
    api_client = AsgiTestClient(create_api_app())
    rt_client = AsgiTestClient(create_runtime_app())
    gw_client = AsgiTestClient(create_agentgateway_app(daily_usd_cap=150.0))

    # Layer 4: Channel Gateway verifies WhatsApp webhook HMAC & normalises to CloudEvents 1.0
    inbound_payload = {
        "message_id": "wamid.e2e.001",
        "channel": "whatsapp",
        "sender_ref": "taxpayer_deng",
        "text": "How much is PAYE on 250,000 SSP per month?",
        "locale": "en",
    }
    raw_bytes = json.dumps(inbound_payload).encode("utf-8")
    signed = signed_webhook_headers(raw_bytes, cgw_secret, sent_at=int(time.time()))
    r_wh = cgw_client.post(
        "/v1/webhooks/inbound",
        content=raw_bytes,
        headers={**signed, "Content-Type": "application/json"},
    )
    assert r_wh.status_code == 200
    cloud_evt = ConversationEvent.model_validate(r_wh.json()["cloud_event"])

    # Layer 5 & 6: Agent Runtime executes 11-node LangGraph turn through Governed MCP Gateway
    r_turn = rt_client.post(
        "/v1/turns",
        json={
            "message": cloud_evt.data.parts[0].value,
            "thread_id": cloud_evt.subject,
            "locale": cloud_evt.data.locale.value,
            "channel": cloud_evt.data.channel.value,
        },
    )
    assert r_turn.status_code == 200
    turn_data = r_turn.json()
    assert turn_data["tier"] == "T0"
    assert turn_data["answer"]["is_estimate"] is True
    assert any(n["value"] == "25000" for n in turn_data["answer"]["numbers"])

    # Principle 9: Forensic conversation replay reconstructs the turn & audit hash
    r_replay = rt_client.get(f"/v1/turns/{cloud_evt.subject}/replay")
    assert r_replay.status_code == 200
    replay_list = r_replay.json()
    assert len(replay_list) == 1
    assert replay_list[0]["audit_event_hash"] == turn_data["audit_event_hash"]

    # Provider-backed identity is unavailable; the MCP contract is exercised with an explicit test subject.
    r_otp = api_client.post(
        "/v1/identity-link/verify-otp",
        json={"tin": "2003005678", "otp_code": "123456", "step_up": False},
    )
    assert r_otp.status_code == 503
    assert r_otp.json()["code"] == "UPSTREAM_UNAVAILABLE"
    subject_ref = "sub_taxpayer_deng_02"

    exchanged_tok = TokenExchangeService().mint_exchanged_token(
        audience="mcp-ledger",
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=subject_ref,
    )
    r_mcp = gw_client.post(
        "/mcp",
        headers={
            "Mcp-Method": "tools/call",
            "Mcp-Name": "ledger",
            "Authorization": f"Bearer {exchanged_tok}",
            "X-SSRA-Auth-Level": AuthLevel.T1_TIN_BOUND.value,
            "X-SSRA-Subject-Ref": subject_ref,
        },
        json={
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": "get_balance", "arguments": {}},
        },
    )
    assert r_mcp.status_code == 200
    assert r_mcp.json()["structured_content"]["tin_masked"] == "••••5678"
    assert r_mcp.json()["structured_content"]["total_outstanding_ssp"] == "1450000"

    # Layer 11: ChannelPort formats outbound response for all 6 channels & SIEM exports audit
    assert len(CHANNEL_PORT_REGISTRY) == 6
    wa_port = get_channel_port(ChannelName.WHATSAPP)
    from ssra_core import Answer

    ans_model = Answer.model_validate(turn_data["answer"])
    wa_out = wa_port.format_outbound(ans_model)
    assert "https://etax.nra.gov.ss/" in wa_out["text"]

    # Layer 5 Core API: taxpayer conversation creation and fail-closed staff routes
    r_conv = api_client.post(
        "/v1/conversations",
        json={"channel": "whatsapp", "locale": LocaleCode.EN.value},
    )
    conv_id = r_conv.json()["id"]
    r_copilot = api_client.post(
        f"/v1/conversations/{conv_id}/copilot-draft",
        json={"taxpayer_question": "Where do I pay my assessment?"},
    )
    assert r_copilot.status_code == 403
    assert r_copilot.json()["code"] == "NOT_AUTHORIZED"

    # Verify SIEM OCSF/CEF formatting
    from ssra_security import HashChainedAuditLedger

    ledger = HashChainedAuditLedger()
    ev = ledger.append(
        actor="ssra-e2e",
        on_behalf_of=subject_ref,
        action="e2e.verified",
        resource=f"thread://{cloud_evt.subject}",
        payload={"ok": True},
    )
    assert format_audit_event_as_ocsf(ev).severity == "SEV-4"
    assert "CEF:0|SSRA|SSRAAssist|" in format_audit_event_as_cef(ev)
