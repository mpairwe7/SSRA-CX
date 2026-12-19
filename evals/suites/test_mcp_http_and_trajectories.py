"""Phase 2 MCP HTTP Streamable Fault-Injection & 15-Scenario Trajectory Evaluation Suite (`FLOW-G02`, `EVAL-G09`)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from ssra_core import AuthLevel, McpErrorCode, SSRAError
from ssra_mcp import MCP_PROTOCOL_VERSION
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.tools import GovernedMcpGatewayClient

ROOT = Path(__file__).resolve().parents[2]


class _AsgiSyncTransport(httpx.BaseTransport):
    def __init__(self, app: Any) -> None:
        self.test_client = TestClient(app)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        resp = self.test_client.request(
            method=request.method,
            url=str(request.url),
            headers=dict(request.headers),
            content=request.content,
        )
        return httpx.Response(
            status_code=resp.status_code,
            headers=dict(resp.headers),
            content=resp.content,
            request=request,
        )

    def close(self) -> None:
        self.test_client.close()


def test_mcp_http_streamable_end_to_end_t0_t1_and_fault_injection() -> None:
    gw_app = create_agentgateway_app(daily_usd_cap=10.0)
    transport = _AsgiSyncTransport(gw_app)
    client = GovernedMcpGatewayClient(
        gateway_base_url="http://127.0.0.1:8090",
        http_transport=transport,
    )
    try:
        t0_art = client.invoke_tool(
            server_name="tax-facts",
            tool_name="calculate_paye_estimate",
            arguments={"gross_monthly_ssp": "250000"},
        )
        assert t0_art.structured_content["estimated_tax_ssp"] == "25000"

        t1_art = client.invoke_tool(
            server_name="ledger",
            tool_name="get_balance",
            arguments={},
            auth_level=AuthLevel.T1_TIN_BOUND,
            subject_ref="sub_taxpayer_amina_01",
        )
        assert t1_art.server == "ledger" and t1_art.tool == "get_balance"

        bad_sess = transport.test_client.post(
            "/mcp",
            headers={
                "Mcp-Method": "tools/list",
                "Mcp-Name": "tax-facts",
                "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
                "Mcp-Session-Id": "legacy-session-1",
            },
            json={},
        )
        assert bad_sess.status_code == 400

        spend_r = transport.test_client.post("/v1/spend/record", json={"cost_usd": 10.0})
        assert spend_r.status_code == 200
        with pytest.raises(SSRAError) as cap_exc:
            client.invoke_tool(
                server_name="tax-facts",
                tool_name="calculate_paye_estimate",
                arguments={"gross_monthly_ssp": "100000"},
            )
        assert cap_exc.value.code == McpErrorCode.RATE_LIMITED
        assert "Retry-After=30s" in cap_exc.value.message
    finally:
        client.close()


def test_mcp_http_transport_faults_trip_circuit_breaker_and_reject_bad_json_and_hosts() -> None:
    for bad_url in (
        "https://evil.example.com",
        "http://agentgateway:8090",
        "https://10.0.0.5:8090",
    ):
        with pytest.raises(SSRAError) as ssrf_exc:
            GovernedMcpGatewayClient(gateway_base_url=bad_url)
        assert ssrf_exc.value.code == McpErrorCode.NOT_AUTHORIZED

    for allowed_url in (
        "https://mcp.ssra.gov.ss",
        "https://agentgateway.ssra.svc.cluster.local:8090",
    ):
        ok_client = GovernedMcpGatewayClient(
            gateway_base_url=allowed_url,
            http_transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
        )
        ok_client.close()

    def _drop_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("server disconnected mid-stream")

    drop_client = GovernedMcpGatewayClient(
        gateway_base_url="http://127.0.0.1:8090",
        http_transport=httpx.MockTransport(_drop_handler),
    )
    try:
        for _ in range(3):
            with pytest.raises(SSRAError) as exc:
                drop_client.invoke_tool(
                    server_name="tax-facts",
                    tool_name="calculate_paye_estimate",
                    arguments={"gross_monthly_ssp": "250000"},
                )
            assert exc.value.code == McpErrorCode.UPSTREAM_UNAVAILABLE
        assert drop_client.circuit_breakers["tax-facts"].state == "OPEN"
    finally:
        drop_client.close()

    bad_json_client = GovernedMcpGatewayClient(
        gateway_base_url="http://127.0.0.1:8090",
        http_transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"not-json{")),
    )
    try:
        with pytest.raises(SSRAError) as json_exc:
            bad_json_client.invoke_tool(
                server_name="tax-facts",
                tool_name="calculate_paye_estimate",
                arguments={"gross_monthly_ssp": "250000"},
            )
        assert json_exc.value.code == McpErrorCode.UPSTREAM_UNAVAILABLE
    finally:
        bad_json_client.close()

    auth_err_client = GovernedMcpGatewayClient(
        gateway_base_url="http://127.0.0.1:8090",
        http_transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                401, json={"error": {"code": "NOT_AUTHORIZED", "message": "Expired RFC 8693 token"}}
            )
        ),
    )
    try:
        with pytest.raises(SSRAError) as auth_exc:
            auth_err_client.invoke_tool(
                server_name="ledger",
                tool_name="get_balance",
                arguments={},
                auth_level=AuthLevel.T1_TIN_BOUND,
                subject_ref="sub_taxpayer_amina_01",
            )
        assert auth_exc.value.code == McpErrorCode.NOT_AUTHORIZED
        assert auth_exc.value.status_code == 401
    finally:
        auth_err_client.close()

    error_cases: tuple[tuple[int, dict[str, Any], McpErrorCode], ...] = (
        (400, {"error": {"message": "bad args"}}, McpErrorCode.VALIDATION_FAILED),
        (409, {"error": {"message": "slot conflict"}}, McpErrorCode.VALIDATION_FAILED),
        (422, {"error": {"message": "idempotency mismatch"}}, McpErrorCode.VALIDATION_FAILED),
        (404, {"error": {"message": "missing tool"}}, McpErrorCode.NOT_FOUND),
        (500, {"error": {"message": "server crash"}}, McpErrorCode.UPSTREAM_UNAVAILABLE),
        (
            403,
            {"error": {"code": "STEP_UP_REQUIRED", "message": "OTP required"}},
            McpErrorCode.STEP_UP_REQUIRED,
        ),
        (200, {"unexpected": True}, McpErrorCode.UPSTREAM_UNAVAILABLE),
        (200, {"structured_content": None}, McpErrorCode.UPSTREAM_UNAVAILABLE),
        (200, {"structured_content": [], "provenance": "bad"}, McpErrorCode.UPSTREAM_UNAVAILABLE),
    )
    for status_code, body, expected_code in error_cases:
        call_count = 0

        def _resp_handler(
            _req: httpx.Request,
            sc: int = status_code,
            payload: dict[str, Any] = body,
        ) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(sc, json=payload)

        err_client = GovernedMcpGatewayClient(
            gateway_base_url="http://127.0.0.1:8090",
            http_transport=httpx.MockTransport(_resp_handler),
        )
        try:
            with pytest.raises(SSRAError) as mapped_exc:
                err_client.invoke_tool(
                    server_name="tax-facts",
                    tool_name="calculate_paye_estimate",
                    arguments={"gross_monthly_ssp": "250000"},
                )
            assert mapped_exc.value.code == expected_code
            if status_code in (400, 403, 404, 409, 422):
                assert mapped_exc.value.status_code == status_code
                assert call_count == 1
                assert err_client.circuit_breakers["tax-facts"].state == "CLOSED"
        finally:
            err_client.close()

    rate_limit_calls = 0

    def _rate_limit_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal rate_limit_calls
        rate_limit_calls += 1
        return httpx.Response(429, text="Too Many Requests", headers={"Retry-After": "45"})

    plain_429_client = GovernedMcpGatewayClient(
        gateway_base_url="http://127.0.0.1:8090",
        http_transport=httpx.MockTransport(_rate_limit_handler),
    )
    try:
        with pytest.raises(SSRAError) as plain_429_exc:
            plain_429_client.invoke_tool(
                server_name="tax-facts",
                tool_name="calculate_paye_estimate",
                arguments={"gross_monthly_ssp": "250000"},
            )
        assert plain_429_exc.value.code == McpErrorCode.RATE_LIMITED
        assert "Retry-After=45s" in plain_429_exc.value.message
        assert rate_limit_calls == 1
        assert plain_429_client.circuit_breakers["tax-facts"].state == "CLOSED"
    finally:
        plain_429_client.close()

    userinfo_url = "http://" + "alice" + ":x@" + "127.0.0.1:8090"
    with pytest.raises(SSRAError) as userinfo_exc:
        GovernedMcpGatewayClient(gateway_base_url=userinfo_url)
    assert userinfo_exc.value.code == McpErrorCode.NOT_AUTHORIZED


def test_mcp_http_env_var_opt_in_and_fail_closed_missing_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_MCP_TRANSPORT", "http")
    monkeypatch.delenv("SSRA_AGENTGATEWAY_URL", raising=False)
    with pytest.raises(SSRAError) as missing_exc:
        GovernedMcpGatewayClient()
    assert missing_exc.value.code == McpErrorCode.UPSTREAM_UNAVAILABLE

    monkeypatch.setenv("SSRA_AGENTGATEWAY_URL", "http://127.0.0.1:8090")
    gw_app = create_agentgateway_app(daily_usd_cap=10.0)
    transport = _AsgiSyncTransport(gw_app)
    client = GovernedMcpGatewayClient(http_transport=transport)
    try:
        assert client.gateway_base_url == "http://127.0.0.1:8090"
        art = client.invoke_tool(
            server_name="tax-facts",
            tool_name="calculate_paye_estimate",
            arguments={"gross_monthly_ssp": "250000"},
        )
        assert art.structured_content["estimated_tax_ssp"] == "25000"
    finally:
        client.close()


def test_nested_otlp_capture_events_and_eac_customs_boundary() -> None:
    from ssra_core import IntentName, LocaleCode, otlp_exporter
    from ssra_runtime.nodes.understand import classify_intent_deterministic

    with otlp_exporter.capture_events() as (outer_spans, _):
        with otlp_exporter.capture_events() as (inner_spans, _):
            pass
        otlp_exporter.emit_span(
            name="nested_probe",
            attributes={"probe": True},
            traceparent="00-" + "1" * 32 + "-" + "2" * 16 + "-01",
        )
        assert len(inner_spans) == 0
        assert len(outer_spans) == 1

    legit_eac = classify_intent_deterministic(
        "What is the South Sudan customs clearance procedure for Tanzania transit cargo at Nimule?",
        LocaleCode.EN,
    )
    assert legit_eac.intent != IntentName.OUT_OF_SCOPE
    foreign_tra = classify_intent_deterministic(
        "What is the Tanzania (TRA) VAT filing rate?",
        LocaleCode.EN,
    )
    assert foreign_tra.intent == IntentName.OUT_OF_SCOPE
    scam_with_foreign_ref = classify_intent_deterministic(
        "Report a scam caller claiming to collect Tanzania TRA VAT for SSRA",
        LocaleCode.EN,
    )
    assert scam_with_foreign_ref.intent == IntentName.REPORT_SCAM


def test_15_scenario_stateful_trajectory_tool_f1_and_otel_trace_paths() -> None:
    spec = importlib.util.spec_from_file_location(
        "run_eval_report_traj", ROOT / "tools" / "run_eval_report.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    stats = mod.run_stateful_trajectory_benchmark(SSRAConversationRuntime())
    assert stats["scenarios_total"] == 15
    assert stats["trajectory_completion"] >= 0.95
    assert stats["tool_call_f1"] >= 0.95
    assert stats["step_efficiency_ratio"] >= 0.90
    assert stats["otel_trace_path_accuracy"] == 1.0
