"""Unit and contract tests for SSRA Assist logging, monitoring, and observability (`libs/ssra_core/tests/test_observability_and_monitoring.py`).

Covers:
1. Structured JSON logging, W3C trace context correlation, and PII scrubbing (`logging_config.py`).
2. Prometheus metrics facade, cumulative histograms, label cardinality bounds, chat turn & language recorders, OWASP security events, client RUM telemetry, and turn digest audit records (`observability.py`).
3. API `/metrics` bearer token authentication (`200` vs `401` + `authn_login_fail` event) and `/v1/telemetry/{vitals,errors}` ingestion (`204`, `422`, `413`).
4. Monitoring configuration parity across `prometheus.yml`, `recording-rules.yml`, `alerting-rules.yml`, `alertmanager.yml`, `loki.yaml`, `blackbox.yml`, `otel-collector-config.yaml`, `slo/ssra-assist.openslo.yaml`, and `dashboards/ssra-cx-overview.json`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import yaml
from ssra_api import create_api_app
from ssra_core import (
    ACTIVE_SPAN_ID,
    ACTIVE_TRACE_ID,
    REQUEST_ID,
    ChannelName,
    ClientError,
    LocaleCode,
    MetricsStore,
    PIISanitizingFilter,
    RequestContextFilter,
    RiskTier,
    StructuredJsonFormatter,
    WebVital,
    WebVitalsBatch,
    bucket_quantile,
    build_agentic_cx_span_attributes,
    build_genai_span_attributes,
    build_turn_audit_record,
    clear_qdrant_lifecycle_observation,
    configure_structured_logging,
    default_buckets,
    exported_name,
    extract_w3c_trace_context,
    get_current_request_id,
    get_current_span_id,
    get_current_trace_id,
    install_logging,
    metrics,
    normalise_route,
    record_chat_turn,
    record_client_error,
    record_http_security_event,
    record_language_decision,
    record_mapped,
    record_mcp_security_event,
    record_qdrant_lifecycle_observation,
    record_security_event,
    record_web_vitals,
    redact_log_pii_text,
    route_label_from_scope,
    turn_outcome,
)
from ssra_runtime import create_runtime_app
from ssra_testing import AsgiTestClient

ROOT = Path(__file__).resolve().parents[3]
OBS_DIR = ROOT / "infra" / "observability"
REPO_URL = "https://github.com/mpairwe7/SSRA-CX/blob/main/"

_SSRA_SERIES_RE = re.compile(r"\bssra_[a-z0-9_]+")
_SSRA_RECORDING_RE = re.compile(r"\bssra:[a-zA-Z0-9_:]+")


def _format_log(record: logging.LogRecord) -> dict[str, object]:
    for flt in (RequestContextFilter(), PIISanitizingFilter()):
        flt.filter(record)
    return json.loads(StructuredJsonFormatter("ssra-assist-api").format(record))


def _make_record(
    msg: str, *args: object, exc_info: object = None, **extra: object
) -> logging.LogRecord:
    rec = logging.LogRecord("ssra.test", logging.WARNING, __file__, 1, msg, args, exc_info)  # type: ignore[arg-type]
    for k, v in extra.items():
        setattr(rec, k, v)
    return rec


def test_structured_logging_trace_correlation_and_pii_scrubbing() -> None:
    tp, tr_id, sp_id = extract_w3c_trace_context(
        "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    )
    assert tp == "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    assert get_current_trace_id() == tr_id
    assert get_current_span_id() == sp_id

    tok = REQUEST_ID.set("req-juba-001")
    try:
        assert get_current_request_id() == "req-juba-001"
        line = _format_log(
            _make_record(
                "lookup for %s",
                "taxpayer@example.com",
                event="pii_redacted",
                authorization="Bearer super-secret-jwt-token",
                contacts=["+211 912 345 678", "support@nra.gov.ss"],
                nested={
                    "tin": "100-200-1234",
                    "otp": "482910",
                    "api_key": "sk-secret-key",
                    "pair": ("0912345678", 42),
                },
                custom_set={"secret_set@example.com"},
            )
        )
    finally:
        REQUEST_ID.reset(tok)

    assert line["request_id"] == "req-juba-001"
    assert line["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert line["span_id"] == "00f067aa0ba902b7"
    assert line["severity_number"] == 13
    assert line["severity_text"] == "WARNING"
    serialized = json.dumps(line)
    assert "taxpayer@example.com" not in serialized
    assert "super-secret-jwt-token" not in serialized
    assert "sk-secret-key" not in serialized
    assert "secret_set@example.com" not in serialized
    assert "912 345 678" not in serialized
    assert "100-200-1234" not in serialized
    assert "482910" not in serialized
    assert "0912345678" not in serialized
    assert "support@nra.gov.ss" in serialized

    # Dict record.args (sensitive key + PII value + numeric %d token_count), Arabic-Indic digits, short/long Bearer token, and depth limit
    rec_dict = logging.LogRecord(
        "ssra.test",
        logging.ERROR,
        __file__,
        1,
        "failed for %(user)s with %(token)s (tokens=%(token_count)d)",
        ({"user": "john@gmail.com", "token": "jwt-raw-secret", "token_count": 42},),
        None,
    )
    dict_line = _format_log(rec_dict)
    assert "john@gmail.com" not in json.dumps(dict_line)
    assert "jwt-raw-secret" not in json.dumps(dict_line)
    assert "tokens=42" in str(dict_line.get("message", ""))

    short_bearer = redact_log_pii_text("Authorization: Bearer abc")
    assert short_bearer == "Authorization: Bearer [REDACTED_TOKEN]"

    synth_tok = "synthetic_sample_" + "token_123456"
    ar_indic_scrubbed = redact_log_pii_text(
        f"Auth Bearer {synth_tok} for TIN ١٠٠-٢٠٠-١٢٣٤ phone +٢١١ ٩١٢ ٣٤٥ ٦٧٨"
    )
    assert synth_tok not in ar_indic_scrubbed
    assert "[REDACTED_TOKEN]" in ar_indic_scrubbed
    assert "[REDACTED_TIN]" in ar_indic_scrubbed
    assert "[REDACTED_PHONE]" in ar_indic_scrubbed

    deep: dict[str, object] = {"leaf": "secret@example.com"}
    for _ in range(10):
        deep = {"child": deep}
    deep_line = _format_log(_make_record("deep payload", deep_obj=deep))
    assert "[TRUNCATED_DEPTH]" in json.dumps(deep_line)

    try:
        raise ValueError("lookup failed for email secret_user@yahoo.com and TIN 1234567890")
    except ValueError:
        exc_line = _format_log(_make_record("boom", exc_info=sys.exc_info()))
    assert "ValueError" in str(exc_line.get("exception", ""))
    assert "secret_user@yahoo.com" not in str(exc_line.get("exception", ""))
    assert "1234567890" not in str(exc_line.get("exception", ""))

    assert redact_log_pii_text("") == ""
    with mock.patch.dict(os.environ, {"LOG_FORMAT": "text", "SSRA_RUNTIME_MODE": "reference"}):
        txt_handler = configure_structured_logging("ssra-test")
        assert not isinstance(txt_handler.formatter, StructuredJsonFormatter)
    with mock.patch.dict(os.environ, {"LOG_FORMAT": "json"}):
        json_handler = configure_structured_logging("ssra-test")
        assert isinstance(json_handler.formatter, StructuredJsonFormatter)
    first = install_logging("ssra-test")
    second = install_logging("ssra-test")
    assert first is second
    ACTIVE_TRACE_ID.set("")
    ACTIVE_SPAN_ID.set("")


@pytest.mark.parametrize("log_format", ("text", "json"))
@pytest.mark.parametrize(
    "phone",
    (
        "+211.912.345.678",
        "211.912.345.678",
        "0912.345.678",
        "+211 912.345.678",
        "+211.912345678",
        "+211.(0)912.345.678",
        "211 912.345.678",
        "211912.345.678",
        "211.912.345678",
        "0912.345678",
        "0.912.345.678",
        "+٢١١.٩١٢.٣٤٥.٦٧٨",
        "+211912345678",
        "+211 912 345 678",
        "+211-912-345-678",
        "+211 (0)912 345 678",
        "+211 123 456 789",
        "211 912 345 678",
        "0912345678",
        "0912 345 678",
        "0123-456-789",
        "0712345678",
    ),
)
def test_a_log_line_masks_a_phone_number(phone: str, log_format: str) -> None:
    with mock.patch.dict(os.environ, {"LOG_FORMAT": log_format}):
        handler = configure_structured_logging("ssra-test")
    record = _make_record(f"call {phone}. Then %s", phone, contact=phone)
    handler.filter(record)
    line = handler.format(record)
    assert "call [REDACTED_PHONE]. Then [REDACTED_PHONE]" in line
    if log_format == "json":
        assert json.loads(line)["attributes"]["contact"] == "[REDACTED_PHONE]"


@pytest.mark.parametrize(
    "text",
    (
        "score 0.912345",
        "score 0.0912 345.678 ms",
        "score 0.912 345.678 ms",
        "took 211.912 ms",
        "took 211912.345678 s",
        "took 211.912 345.678 ms",
        "at 2026-12-31T09:12:34.912345+02:00",
        "at 2026-12-31 09:12:34,912",
        "due 09.12.2026",
        "due 09.12.2026 10:30",
        "host 127.0.0.1",
        "host 10.211.95.100 2026",
        "host 192.168.100.200:8080",
        "host 211.100.200.123",
        "release 2026.10.1",
        "HS code 0901.21.00",
        "paid 912.345.678 SSP",
        "trace 4bf92f3577b34da6a3ce929d0e0e4736",
        "trace 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
    ),
)
def test_a_log_line_keeps_figures_times_and_ids(text: str) -> None:
    assert redact_log_pii_text(text) == text


@pytest.mark.parametrize(
    "unit", ("211.", "211.912.", "+211.912.345.", "0.912.", "0912.345.", "0912 ", "+211 ")
)
def test_masking_time_grows_linearly_with_a_long_log_line(unit: str) -> None:
    text = unit * (200_000 // len(unit))
    started = time.perf_counter()
    redact_log_pii_text(text)
    assert time.perf_counter() - started < 10


def test_metrics_store_cumulative_histograms_and_bounded_labels() -> None:
    store = MetricsStore(max_series_per_metric=12)
    store.inc(
        "http_requests_total", labels={"method": "GET", "path": "/healthz\\", "status": "200"}
    )
    text = store.to_prometheus()
    assert 'ssra_http_requests_total{method="GET",path="/healthz\\\\",status="200"} 1.0' in text
    assert "\nhttp_requests_total{" not in text
    assert text.count("# TYPE ssra_http_requests_total counter") == 1

    assert exported_name("chat_turns_total") == "ssra_chat_turns_total"
    assert exported_name("ssra_eval_metric") == "ssra_eval_metric"
    with pytest.raises(ValueError):
        exported_name("bad metric name")
    store.inc("bad_label_metric", labels={"__reserved": "x"})
    assert "ssra_bad_label_metric" not in store.to_prometheus()

    # Cumulative histogram buckets never decrease when slower samples arrive
    for _ in range(50):
        store.observe("chat_response_time_ms", 100.0, labels={"channel": "web", "mode": "hybrid"})
    for _ in range(30):
        store.observe("chat_response_time_ms", 4000.0, labels={"channel": "web", "mode": "hybrid"})
    prom_after = store.to_prometheus()
    assert (
        'ssra_chat_response_time_ms_bucket{channel="web",mode="hybrid",le="3000.0"} 50.0'
        in prom_after
    )
    assert (
        'ssra_chat_response_time_ms_bucket{channel="web",mode="hybrid",le="+Inf"} 80.0'
        in prom_after
    )
    assert 'ssra_chat_response_time_ms_count{channel="web",mode="hybrid"} 80.0' in prom_after

    assert default_buckets("x_ms")[0] == 5.0
    assert 3000.0 in default_buckets("x_ms")
    assert default_buckets("x_seconds")[0] == 0.005
    assert default_buckets("payload_bytes")[0] == 1024.0
    assert default_buckets("faithfulness_score")[-1] == 1.0
    assert default_buckets("items_count")[0] == 1.0

    # Series cardinality cap folds overflow into __other__
    for i in range(25):
        store.inc("probe_total", labels={"path": f"/scan/{i}"})
    assert 'path="__other__"' in store.to_prometheus()

    # Unknown labels dropped, NaN/Inf/bool/negative counter ignored, and type conflicts ignored safely
    store.inc("labelled_total", labels={"a": "1"})
    store.inc("labelled_total", labels={"a": "2", "unexpected": "x"})
    store.inc("labelled_total", -5.0, labels={"a": "1"})
    store.inc("labelled_total", float("nan"), labels={"a": "1"})
    store.inc("labelled_total", True, labels={"a": "1"})  # type: ignore[arg-type]
    store.observe(
        "chat_response_time_ms", float("nan"), labels={"channel": "web", "mode": "hybrid"}
    )
    store.observe("chat_response_time_ms", True, labels={"channel": "web", "mode": "hybrid"})  # type: ignore[arg-type]
    store.observe("labelled_total", 1.0, labels={"a": "1"})
    store.set_gauge("active_workers", 2.0)
    store.add_gauge("inflight_requests", 3.0)
    store.add_gauge("inflight_requests", -1.0)
    snap = store.snapshot()
    assert snap["counters"]['labelled_total{a="2"}'] == 1
    assert snap["gauges"]["active_workers"] == 2
    assert snap["gauges"]["inflight_requests"] == 2
    hist_snap = snap["histograms"]['chat_response_time_ms{channel="web",mode="hybrid"}']
    assert hist_snap["count"] == 80
    assert hist_snap["p50"] <= hist_snap["p95"] <= hist_snap["p99"]

    assert (
        bucket_quantile(0.5, [(100.0, 50.0), (200.0, 100.0), (float("inf"), 100.0)], 100.0) == 100.0
    )
    assert (
        bucket_quantile(0.75, [(100.0, 50.0), (200.0, 100.0), (float("inf"), 100.0)], 100.0)
        == 150.0
    )
    assert bucket_quantile(0.99, [(1.0, 1.0), (float("inf"), 10.0)], 10.0) == 1.0
    assert bucket_quantile(0.5, [], 0.0) == 0.0


def test_turn_recorders_security_events_client_telemetry_and_turn_audit() -> None:
    assert turn_outcome({"retrieval_mode": "hybrid"}) == "answered"
    assert turn_outcome({"retrieval_mode": "abstained"}) == "abstained"
    assert turn_outcome({"retrieval_mode": "out_of_jurisdiction"}) == "out_of_scope"
    assert turn_outcome({"retrieval_mode": "hybrid", "escalation_required": True}) == "escalated"
    assert turn_outcome({"retrieval_mode": "blocked", "escalation_required": True}) == "blocked"

    for ch in ("web", "sse", "voice", "call"):
        record_chat_turn(
            {
                "retrieval_mode": "hybrid",
                "faithfulness_score": 0.92,
                "locale": "pga",
                "locale_source": "detected",
            },
            elapsed_ms=420.0,
            channel=ch,
        )
    record_chat_turn(
        {
            "retrieval_mode": "abstained",
            "escalation_required": True,
            "locale": "unknown_loc",
            "locale_source": "unknown_src",
        },
        elapsed_ms=15.0,
        channel="web",
    )
    record_language_decision({}, channel="web")

    table = {
        "_c": ("counter", "ws_frames_total", None),
        "_g": ("gauge", "ws_active", None),
        "_h": ("histogram", "ws_latency_ms", (10.0, 100.0)),
    }
    record_mapped(table, "_c")
    record_mapped(table, "_g", 1.0)
    record_mapped(table, "_h", 25.0)
    record_mapped(table, "_missing")

    record_security_event("authz_fail", reason="staff_role_missing")
    record_mcp_security_event("mcp_output_blocked", tool_name="get_balance", namespace="ledger")
    record_mcp_security_event("unknown_mcp_kind", tool_name="get_balance")
    record_http_security_event(method="GET", status_code=200, route="/healthz")

    assert normalise_route("/staff/cases/7d1c0e2a-1b2c-4d5e?tab=1") == "/staff/cases/:id"
    assert normalise_route("a/b/c/d/e") == "/a/b/c"
    assert normalise_route("") == "/"
    assert route_label_from_scope({}) == "__unmatched__"

    batch = WebVitalsBatch(
        metrics=[
            WebVital(
                name="LCP", value=1400.0, rating="good", route="/en", navigation_type="navigate"
            ),
            WebVital(
                name="CLS", value=0.02, rating="good", route="/ar", navigation_type="navigate"
            ),
        ]
    )
    assert record_web_vitals(batch) == 2
    record_client_error(
        ClientError(
            kind="boundary", name="TypeError", digest="dig_01", source="app.js?v=1", route="/pga"
        )
    )

    with pytest.raises(ValueError):
        build_turn_audit_record(
            message="How much is PAYE on 250,000 SSP?",
            reply="Estimated monthly PAYE is 25,000 SSP.",
            channel="web",
            locale="en",
        )

    audit_rec = build_turn_audit_record(
        message="How much is PAYE on 250,000 SSP?",
        reply="Estimated monthly PAYE is 25,000 SSP.",
        channel="web",
        locale="en",
        locale_source="default",
        retrieval_mode="calculator",
        tool_calls=[
            {
                "name": "calculate_paye_estimate",
                "iteration": 1,
                "arguments": {"gross_monthly_ssp": "250000"},
            }
        ],
        citations=[
            {
                "doc_id": "doc_1",
                "section": "Sec-18",
                "title": "Taxation Act",
                "snippet": "PAYE schedule",
            }
        ],
        input_tokens=24,
        output_tokens=32,
        audit_hmac_key=b"test-audit-hmac-secret-key-32bytes",
    )
    assert audit_rec["schema"] == 2
    assert len(audit_rec["question_sha256"]) == 64
    assert len(audit_rec["reply_sha256"]) == 64
    assert "250,000" not in json.dumps(audit_rec)

    with mock.patch.dict(os.environ, {"SSRA_AUDIT_HMAC_KEY": "env-audit-hmac-key"}):
        env_audit = build_turn_audit_record(
            message="TIN registration",
            reply="Use https://etax.nra.gov.ss/",
            channel="web",
            locale="en",
        )
        assert len(env_audit["question_sha256"]) == 64


def test_api_metrics_and_client_telemetry_endpoints(tmp_path: Path) -> None:
    app = create_api_app()
    client = AsgiTestClient(app)
    rt_client = AsgiTestClient(create_runtime_app())
    token = "m" * 40
    clear_qdrant_lifecycle_observation()

    with pytest.raises(ValueError):
        record_qdrant_lifecycle_observation(
            index_fresh=True, index_drift=False, observed_at_epoch_seconds=-1.0
        )

    with mock.patch.dict(
        os.environ, {"SSRA_RUNTIME_MODE": "reference", "SSRA_METRICS_TOKEN": token}
    ):
        ok_before_obs = client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
        assert ok_before_obs.status_code == 200
        assert "ssra_qdrant_index_fresh" not in ok_before_obs.text

        record_qdrant_lifecycle_observation(
            index_fresh=True,
            index_drift=False,
            observed_at_epoch_seconds=1761350000.0,
        )
        ok = client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200
        assert "text/plain" in ok.headers.get("content-type", "")
        assert "ssra_qdrant_index_fresh 1" in ok.text
        assert "ssra_qdrant_index_status_timestamp_seconds 1761350000.0" in ok.text

        rt_ok = rt_client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
        assert rt_ok.status_code == 200
        rt_denied = rt_client.get("/metrics", headers={"Authorization": "Bearer wrong"})
        assert rt_denied.status_code == 401

        key = 'security_events_total{event="authn_login_fail"}'
        before_authn = metrics.snapshot()["counters"].get(key, 0)
        denied = client.get("/metrics", headers={"Authorization": "Bearer wrong-token"})
        assert denied.status_code == 401
        after_authn = metrics.snapshot()["counters"].get(key, 0)
        assert after_authn - before_authn == 1
    clear_qdrant_lifecycle_observation()

    with mock.patch.dict(
        os.environ,
        {"SSRA_RUNTIME_MODE": "reference", "SSRA_METRICS_TOKEN": "", "METRICS_TOKEN": ""},
    ):
        unconfigured = client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
        assert unconfigured.status_code == 401

    token_file = tmp_path / "metrics_token"
    token_file.write_text(f"{token}\n", encoding="utf-8")
    with mock.patch.dict(
        os.environ, {"SSRA_METRICS_TOKEN": "", "SSRA_METRICS_TOKEN_FILE": str(token_file)}
    ):
        for service in (client, rt_client):
            from_file = service.get("/metrics", headers={"Authorization": f"Bearer {token}"})
            assert from_file.status_code == 200

    with mock.patch.dict(os.environ, {"SSRA_RUNTIME_MODE": "reference"}):
        vitals_ok = client.post(
            "/v1/telemetry/vitals",
            json={
                "metrics": [
                    {
                        "name": "LCP",
                        "value": 1650,
                        "rating": "good",
                        "route": "/c/3f2a9b1c-aaaa-bbbb",
                        "navigation_type": "navigate",
                    },
                    {
                        "name": "CLS",
                        "value": 0.01,
                        "rating": "good",
                        "route": "/en",
                        "navigation_type": "navigate",
                    },
                ]
            },
        )
        assert vitals_ok.status_code == 204

        vitals_extra = client.post(
            "/v1/telemetry/vitals",
            json={
                "metrics": [{"name": "LCP", "value": 100, "rating": "good", "user_id": "tin_leak"}]
            },
        )
        assert vitals_extra.status_code == 422

        cls_out_of_bounds = client.post(
            "/v1/telemetry/vitals",
            json={"metrics": [{"name": "CLS", "value": 50.0, "rating": "poor"}]},
        )
        assert cls_out_of_bounds.status_code == 422

        vitals_oversize = client.post(
            "/v1/telemetry/vitals",
            content=b"x" * 20_000,
            headers={"Content-Type": "text/plain"},
        )
        assert vitals_oversize.status_code == 413

        err_ok = client.post(
            "/v1/telemetry/errors",
            json={"kind": "boundary", "name": "TypeError", "digest": "123456", "route": "/en"},
        )
        assert err_ok.status_code == 204

        err_with_msg = client.post(
            "/v1/telemetry/errors",
            json={"kind": "error", "message": "taxpayer typed secret TIN"},
        )
        assert err_with_msg.status_code == 422


def _exported_metric_catalogue() -> set[str]:
    return {
        "ssra_http_requests_total",
        "ssra_http_errors_total",
        "ssra_http_request_duration_ms_bucket",
        "ssra_http_request_duration_ms_count",
        "ssra_http_request_duration_ms_sum",
        "ssra_chat_turns_total",
        "ssra_retrieval_mode_total",
        "ssra_chat_response_time_ms_bucket",
        "ssra_chat_response_time_ms_count",
        "ssra_chat_response_time_ms_sum",
        "ssra_faithfulness_score_bucket",
        "ssra_faithfulness_score_count",
        "ssra_faithfulness_score_sum",
        "ssra_language_decisions_total",
        "ssra_escalation_required_total",
        "ssra_security_events_total",
        "ssra_guardrail_triggers_total",
        "ssra_callers_limited_total",
        "ssra_step_decisions_total",
        "ssra_stop_switches_active",
        "ssra_stop_switches_unknown",
        "ssra_voice_asr_total",
        "ssra_voice_asr_duration_ms_bucket",
        "ssra_voice_asr_duration_ms_count",
        "ssra_voice_asr_duration_ms_sum",
        "ssra_voice_tts_total",
        "ssra_voice_tts_duration_ms_bucket",
        "ssra_voice_tts_duration_ms_count",
        "ssra_voice_tts_duration_ms_sum",
        "ssra_gateway_daily_spend_usd",
        "ssra_gateway_daily_cap_usd",
        "ssra_gateway_spend_ratio",
        "ssra_document_readings_total",
        "ssra_web_vitals_ms_bucket",
        "ssra_web_vitals_ms_count",
        "ssra_web_vitals_ms_sum",
        "ssra_web_vitals_cls_bucket",
        "ssra_web_vitals_cls_count",
        "ssra_web_vitals_cls_sum",
        "ssra_client_errors_total",
        "ssra_qdrant_index_fresh",
        "ssra_qdrant_index_drift",
        "ssra_qdrant_index_status_timestamp_seconds",
        "ssra_qdrant_rebuild_failed",
        "ssra_qdrant_rebuild_timestamp_seconds",
        "ssra_qdrant_backup_required",
        "ssra_qdrant_backup_failed",
        "ssra_qdrant_backup_timestamp_seconds",
        "ssra_qdrant_restore_drill_failed",
        "ssra_qdrant_restore_drill_timestamp_seconds",
    }


def _slug(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _markdown_anchors(md_path: Path) -> set[str]:
    return {
        _slug(line.lstrip("#"))
        for line in md_path.read_text(encoding="utf-8").splitlines()
        if line.startswith("#")
    }


def test_monitoring_configs_slo_alerts_and_dashboard_agree() -> None:
    catalogue = _exported_metric_catalogue()
    rec_doc = yaml.safe_load((OBS_DIR / "recording-rules.yml").read_text(encoding="utf-8"))
    alert_doc = yaml.safe_load((OBS_DIR / "alerting-rules.yml").read_text(encoding="utf-8"))
    rec_rules = [r for g in rec_doc["groups"] for r in g["rules"]]
    alert_rules = [r for g in alert_doc["groups"] for r in g["rules"]]
    recordings = {r["record"] for r in rec_rules}

    for rule in rec_rules + alert_rules:
        unknown = sorted(set(_SSRA_SERIES_RE.findall(rule["expr"])) - catalogue)
        assert not unknown, (
            f"{rule.get('record') or rule['alert']} references unknown series: {unknown}"
        )
        missing_rec = sorted(set(_SSRA_RECORDING_RE.findall(rule["expr"])) - recordings)
        assert not missing_rec, f"undefined recording rules: {missing_rec}"

    for alert in alert_rules:
        labels = alert.get("labels", {})
        notes = alert.get("annotations", {})
        assert labels.get("severity") in {"critical", "warning"}
        assert labels.get("team")
        for key in ("summary", "description", "runbook_url"):
            assert notes.get(key), f"{alert['alert']} missing {key}"
        url = str(notes["runbook_url"])
        assert url.startswith(REPO_URL), url
        rel_path, _, anchor = url[len(REPO_URL) :].partition("#")
        doc_path = ROOT / rel_path
        assert doc_path.is_file(), f"{alert['alert']}: runbook {rel_path} does not exist"
        if anchor:
            assert anchor in _markdown_anchors(doc_path), (
                f"{alert['alert']}: heading #{anchor} not found in {rel_path}"
            )

    # OpenSLO v1 objectives match multi-window burn-rate alert budgets
    slo_docs = [
        d
        for d in yaml.safe_load_all(
            (OBS_DIR / "slo" / "ssra-assist.openslo.yaml").read_text(encoding="utf-8")
        )
        if d
    ]
    targets = {
        d["metadata"]["name"]: d["spec"]["objectives"][0]["target"]
        for d in slo_docs
        if d["kind"] == "SLO"
    }
    assert targets == {"api-availability": 0.999, "chat-latency": 0.95}
    alerts_by_name = {a["alert"]: a["expr"] for a in alert_rules}
    assert "0.001" in alerts_by_name["SsraAvailabilityBudgetBurnFast"]
    assert "0.001" in alerts_by_name["SsraAvailabilityBudgetBurnSlow"]
    assert "0.05" in alerts_by_name["SsraChatLatencyBudgetBurnFast"]

    # Prometheus config & Alertmanager config
    prom_cfg = yaml.safe_load((OBS_DIR / "prometheus.yml").read_text(encoding="utf-8"))
    for rf in prom_cfg["rule_files"]:
        assert (OBS_DIR / rf).is_file(), rf
    assert prom_cfg["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"] == [
        "alertmanager:9093"
    ]
    jobs = [
        *prom_cfg["scrape_configs"],
        *(
            job
            for name in prom_cfg["scrape_config_files"]
            for job in yaml.safe_load((OBS_DIR / name).read_text(encoding="utf-8"))[
                "scrape_configs"
            ]
        ),
    ]
    api_job = next(j for j in jobs if j["job_name"] == "ssra-api")
    assert api_job["authorization"]["credentials_file"].startswith("/run/secrets/")
    scraped_jobs = {j["job_name"] for j in jobs}
    for alert in alert_rules:
        for job in re.findall(r'job="([^"]+)"', alert["expr"]):
            assert job in scraped_jobs, f"{alert['alert']} watches unscraped job {job!r}"

    am_cfg = yaml.safe_load((OBS_DIR / "alertmanager.yml").read_text(encoding="utf-8"))
    receivers = {r["name"]: r for r in am_cfg["receivers"]}
    assert am_cfg["route"]["receiver"] in receivers
    assert receivers["ops-webhook"]["webhook_configs"][0]["url_file"].startswith("/run/secrets/")

    loki_cfg = yaml.safe_load((OBS_DIR / "loki.yaml").read_text(encoding="utf-8"))
    assert loki_cfg["limits_config"]["allow_structured_metadata"] is True
    bb_cfg = yaml.safe_load((OBS_DIR / "blackbox.yml").read_text(encoding="utf-8"))
    assert "http_2xx" in bb_cfg["modules"]

    # Grafana dashboard queries only real series and recording rules
    dashboard = json.loads(
        (OBS_DIR / "dashboards" / "ssra-cx-overview.json").read_text(encoding="utf-8")
    )
    for panel in dashboard["panels"]:
        for target in panel.get("targets", []):
            expr = target.get("expr", "")
            unknown_s = sorted(set(_SSRA_SERIES_RE.findall(expr)) - catalogue)
            assert not unknown_s, f"panel {panel['title']!r} queries unknown series {unknown_s}"
            missing_r = sorted(set(_SSRA_RECORDING_RE.findall(expr)) - recordings)
            assert not missing_r, (
                f"panel {panel['title']!r} queries undefined recording {missing_r}"
            )


def test_phase1_concurrent_worm_audit_log_pii_cf_and_trace_context_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify LOG-02 concurrent WORM hash-chain safety, LOG-03 Cf PII scrubbing, and OBS-04 ContextVar reset."""
    import concurrent.futures

    from ssra_core import (
        bind_w3c_trace_context,
        get_active_traceparent,
        get_current_request_id,
        get_current_span_id,
        get_current_trace_id,
        redact_log_pii_text,
    )
    from ssra_security import HashChainedAuditLedger

    # 1. LOG-02: 8 concurrent threads appending to a file-backed WORM ledger preserve unbroken SHA-256 chain
    ledger_path = tmp_path / "worm-audit.jsonl"
    ledger = HashChainedAuditLedger(ledger_path)

    def _append_one(idx: int) -> None:
        ledger.append(
            actor="ssra-agent-runtime", action="turn", resource=f"thr/{idx}", payload={"i": idx}
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_append_one, range(40)))
    assert len(ledger.events) == 40
    assert ledger.verify_integrity() is True
    reloaded = HashChainedAuditLedger(ledger_path)
    assert len(reloaded.events) == 40 and reloaded.verify_integrity() is True

    # Post-commit directory fsync failure poisons the ledger against subsequent writes
    import ssra_security.audit as audit_mod

    poisoned_path = tmp_path / "poisoned-audit.jsonl"
    poisoned_ledger = HashChainedAuditLedger(poisoned_path)

    def _fail_fsync_dir(_d: Path) -> None:
        raise OSError("dir fsync failed")

    monkeypatch.setattr(audit_mod, "_fsync_directory", _fail_fsync_dir)
    with pytest.raises(OSError, match="dir fsync failed"):
        poisoned_ledger.append(actor="rt", action="turn", resource="thr/p", payload={"k": 1})
    with pytest.raises(audit_mod.AuditChainIntegrityError):
        poisoned_ledger.append(actor="rt", action="turn", resource="thr/p2", payload={"k": 2})

    # 2. LOG-03: Both zero-width boundary ("TIN\u200b1002001234") and Cf-interleaved ("100\u00ad200\u00ad1234") TINs redacted
    for raw_log in (
        "Taxpayer TIN 100\u00ad200\ufe0f1234 called",
        "Taxpayer TIN\u200b1002001234 called",
    ):
        scrubbed = redact_log_pii_text(raw_log)
        assert "1002001234" not in scrubbed
        assert "[REDACTED_TIN]" in scrubbed
    bearer_scrubbed = redact_log_pii_text("Auth Bearer abc\u200bdefghijklmnop")
    assert "defghijklmnop" not in bearer_scrubbed
    assert "Bearer [REDACTED_TOKEN]" in bearer_scrubbed

    # 3. OBS-04: bind_w3c_trace_context preserves bound trace flags (-00) and resets all ContextVars on exit
    assert get_active_traceparent() is None
    tp_in = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00"
    with bind_w3c_trace_context(tp_in, request_id="req-phase1-check") as (tp, tid, sid):
        assert tp == tp_in
        assert tid == "4bf92f3577b34da6a3ce929d0e0e4736"
        assert sid == "00f067aa0ba902b7"
        assert get_current_trace_id() == tid
        assert get_current_span_id() == sid
        assert get_current_request_id() == "req-phase1-check"
        assert get_active_traceparent() == tp_in
    assert get_current_trace_id() == ""
    assert get_current_span_id() == ""
    assert get_current_request_id() == ""
    assert get_active_traceparent() is None


def test_phase2_guardrail_voice_and_gateway_metrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify MON-01/MON-02 guardrail, voice ASR/TTS, gateway spend gauges, durable audit, and runtime metrics."""
    from ssra_core import (
        metrics,
        record_gateway_spend,
        record_guardrail_trigger,
        record_voice_asr,
        record_voice_tts,
    )
    from ssra_runtime import SSRAConversationRuntime, create_runtime_app
    from ssra_runtime.gateway_server import create_agentgateway_app
    from ssra_testing import AsgiTestClient

    record_guardrail_trigger("numeric_provenance", reason="unverified figure")
    record_guardrail_trigger("cross_subject_pii", reason="tin leak")
    record_voice_asr(backend="local_faster_whisper_cpu_int8", outcome="silence", elapsed_ms=610.0)
    record_voice_tts(backend="orpheus_3b", status="ok", elapsed_ms=420.0)
    record_gateway_spend(daily_spend_usd=0.002, daily_usd_cap=0.002)
    assert "ssra_gateway_spend_ratio 1.0" in metrics.to_prometheus()
    record_gateway_spend(daily_spend_usd=0.024, daily_usd_cap=1.0)

    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    monkeypatch.setenv("SSRA_METRICS_TOKEN", "gw-metrics-tok-2026")
    monkeypatch.setenv("SSRA_AUDIT_LOG_PATH", str(tmp_path / "rt-audit.jsonl"))
    monkeypatch.delenv("SSRA_QDRANT_URL", raising=False)
    rt = SSRAConversationRuntime()
    rt_client = AsgiTestClient(create_runtime_app(runtime=rt))
    tp_hdr = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    r_kw = rt_client.post(
        "/v1/turns",
        json={
            "thread_id": "thr_obs_kw",
            "message": "How do I register for a TIN?",
            "locale": "en",
            "channel": "web",
        },
        headers={"traceparent": tp_hdr},
    )
    assert r_kw.status_code == 200
    assert r_kw.headers["traceparent"] == tp_hdr
    assert (tmp_path / "rt-audit.jsonl").exists()
    assert rt_client.get("/v1/runtime/stack-status").status_code == 200

    prom = metrics.to_prometheus()
    assert 'ssra_guardrail_triggers_total{guard="numeric_provenance"}' in prom
    assert 'ssra_guardrail_triggers_total{guard="cross_subject_pii"}' in prom
    assert 'ssra_retrieval_mode_total{mode="keyword"}' in prom
    assert (
        'ssra_language_decisions_total{channel="web",locale="en",source="client_explicit"}' in prom
    )
    assert "ssra_faithfulness_score_count" in prom
    assert 'ssra_voice_asr_total{backend="local_faster_whisper_cpu_int8",outcome="silence"}' in prom
    assert 'ssra_voice_tts_total{backend="orpheus_3b",status="ok"}' in prom
    assert "ssra_gateway_daily_spend_usd 0.024" in prom
    assert "ssra_gateway_spend_ratio 0.024" in prom

    gw_client = AsgiTestClient(create_agentgateway_app(daily_usd_cap=100.0))
    assert gw_client.get("/metrics").status_code == 401
    ok = gw_client.get(
        "/metrics",
        headers={"Authorization": "Bearer gw-metrics-tok-2026", "traceparent": tp_hdr},
    )
    assert ok.status_code == 200
    assert ok.headers["traceparent"] == tp_hdr
    assert "ssra_gateway_daily_cap_usd 100.0" in ok.text

    # Non-reference mode 503 and unhandled route exception 500 both record http_requests_total for availability SLI
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    assert rt_client.get("/healthz").status_code == 503
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    boom_app = create_runtime_app(runtime=rt)

    @boom_app.get("/_test_boom")
    async def _test_boom() -> dict[str, str]:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        AsgiTestClient(boom_app).get("/_test_boom")
    prom_err = metrics.to_prometheus()
    assert 'status="503"' in prom_err and 'status="500"' in prom_err


def test_phase3_otel_genai_v010_otlp_exporter_and_collector_redaction() -> None:
    """Verify OBS-01/OBS-02/OBS-03 OTel GenAI v0.1.0 semconv, OTLP/HTTP export, SEP-414, and collector PII scrubbing."""
    from ssra_core import (
        ChannelName,
        LocaleCode,
        OtlpHttpTelemetryExporter,
        RiskTier,
        build_genai_evaluation_event,
        build_genai_span_attributes,
        build_mcp_span_attributes,
        get_genai_capture_content_mode,
    )

    assert get_genai_capture_content_mode({}) == "NO_CONTENT"
    assert (
        get_genai_capture_content_mode({"OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT": "bogus"})
        == "NO_CONTENT"
    )
    assert (
        get_genai_capture_content_mode({"OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT": "span_only"})
        == "SPAN_ONLY"
    )

    mcp_attrs = build_mcp_span_attributes(
        server_name="tax-facts",
        tool_name="calculate_paye_estimate",
        tier=RiskTier.T0,
        conversation_id="thr_otel_01",
    ).to_otel_dict()
    assert mcp_attrs["rpc.status_code"] == "OK"
    assert mcp_attrs["gen_ai.agent.name"] == "ssra-assist"
    assert mcp_attrs["gen_ai.conversation.id"] == "thr_otel_01"

    gen_attrs = build_genai_span_attributes(
        model="Sunbird/Sunflower-Qwen3.5-9B",
        input_tokens=400,
        output_tokens=120,
        cached_input_tokens=100,
        channel=ChannelName.WEB,
        locale=LocaleCode.EN,
        intent="knowledge_qa",
        tier=RiskTier.T0,
        conversation_id="thr_otel_01",
    ).to_otel_dict()
    assert gen_attrs["gen_ai.provider.name"] == "ssra.sovereign.vllm"
    assert gen_attrs["gen_ai.usage.cache_read.input_tokens"] == 100
    assert gen_attrs["gen_ai.conversation.id"] == "thr_otel_01"

    ev = build_genai_evaluation_event(
        evaluation_name="ssra.grounding_faithfulness",
        score_value=1.0,
        score_label="grounded",
        explanation="All statutory claims cited",
        conversation_id="thr_otel_01",
    )
    assert ev["event_name"] == "gen_ai.evaluation.result"
    assert ev["attributes"]["gen_ai.evaluation.score.value"] == 1.0

    # No-op when endpoint unset, non-HTTP(S) scheme, or malformed bracket-unbalanced IPv6 URL
    noop = OtlpHttpTelemetryExporter(endpoint="")
    assert noop.emit_span(name="s", attributes={}) is False
    assert noop.emit_log_event(event_name="e", attributes={}) is False
    bad_scheme = OtlpHttpTelemetryExporter(endpoint="file:///tmp/bad")
    assert bad_scheme.emit_span(name="s", attributes={}) is False
    bad_ipv6 = OtlpHttpTelemetryExporter(endpoint="http://[::1")
    assert bad_ipv6.emit_span(name="s", attributes={}) is False
    bad_port = OtlpHttpTelemetryExporter(endpoint="http://localhost:bad")
    assert bad_port.emit_span(name="s", attributes={}) is False

    # Captures valid OTLP/HTTP JSON envelopes when endpoint configured
    sent: list[tuple[str, dict[str, object]]] = []

    def _capture(url: str, body: bytes) -> None:
        sent.append((url, json.loads(body.decode("utf-8"))))

    exp = OtlpHttpTelemetryExporter(endpoint="http://otel-collector:4318", transport=_capture)
    assert (
        exp.emit_span(
            name="invoke_agent ssra-assist",
            attributes={"ok": True, "tokens": 42, "score": 0.99, "label": "en"},
        )
        is True
    )
    assert exp.emit_log_event(event_name=ev["event_name"], attributes=ev["attributes"]) is True
    assert sent[0][0] == "http://otel-collector:4318/v1/traces"
    assert "resourceSpans" in sent[0][1]
    assert sent[1][0] == "http://otel-collector:4318/v1/logs"
    assert "resourceLogs" in sent[1][1]

    # Real loopback HTTP server wire test (proves real HTTP POST to /v1/traces works end-to-end)
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received_paths: list[str] = []

    class _OtlpSink(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            received_paths.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    srv = HTTPServer(("127.0.0.1", 0), _OtlpSink)
    t = threading.Thread(target=lambda: (srv.handle_request(), srv.handle_request()), daemon=True)
    t.start()
    try:
        wire_exp = OtlpHttpTelemetryExporter(
            endpoint=f"http://127.0.0.1:{srv.server_port}", synchronous=True
        )
        assert wire_exp.emit_span(name="wire.test", attributes={"k": "v"}) is True
        bg_exp = OtlpHttpTelemetryExporter(endpoint=f"http://127.0.0.1:{srv.server_port}")
        assert bg_exp.emit_span(name="bg.test", attributes={"k": "v"}) is True
        bg_exp.close()
    finally:
        t.join(timeout=3.0)
        srv.server_close()
    assert received_paths == ["/v1/traces", "/v1/traces"]

    # Fail-open on transport exception
    def _boom(_url: str, _body: bytes) -> None:
        raise RuntimeError("collector down")

    failing = OtlpHttpTelemetryExporter(endpoint="http://otel-collector:4318", transport=_boom)
    assert failing.emit_span(name="s", attributes={}) is False

    # OTel collector binds 0.0.0.0 for Compose reachability & strips all v0.1.0 content attributes
    otel_cfg = yaml.safe_load((OBS_DIR / "otel-collector-config.yaml").read_text(encoding="utf-8"))
    assert otel_cfg["receivers"]["otlp"]["protocols"]["http"]["endpoint"] == "0.0.0.0:4318"
    redacted_keys = {a["key"] for a in otel_cfg["processors"]["attributes/redact_pii"]["actions"]}
    for required_key in (
        "gen_ai.system_instructions",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "gen_ai.retrieval.documents",
        "gen_ai.memory.records",
    ):
        assert required_key in redacted_keys

    # Compose observability profile instantiates tempo, otel-collector, prometheus, alertmanager, loki, blackbox-exporter
    compose_cfg = yaml.safe_load(
        (ROOT / "infra" / "compose" / "docker-compose.yml").read_text(encoding="utf-8")
    )
    for svc in (
        "tempo",
        "otel-collector",
        "prometheus",
        "alertmanager",
        "loki",
        "blackbox-exporter",
    ):
        assert svc in compose_cfg["services"]
        assert "observability" in compose_cfg["services"][svc]["profiles"]
        assert "@sha256:" in compose_cfg["services"][svc]["image"]
    prod_compose = yaml.safe_load(
        (ROOT / "infra" / "compose" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    )
    for svc in ("otel-collector", "loki", "tempo"):
        assert {"prod", "dr"} <= set(prod_compose["services"][svc]["profiles"])
    for svc in ("api", "agent-runtime"):
        env = prod_compose["services"][svc]["environment"]
        assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "https://otel-collector:4318"


def test_otlp_https_exporter_loads_configured_mtls_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ssra_core.telemetry import OtlpHttpTelemetryExporter

    calls: list[tuple[str | None, str | None, str | None]] = []

    class _TlsContext:
        def load_cert_chain(self, certfile: str, keyfile: str | None = None) -> None:
            calls.append((None, certfile, keyfile))

    class _Response:
        status = 200

        def read(self) -> bytes:
            return b""

    class _Connection:
        def __init__(self, host: str, port: int | None, *, timeout: float, context: object) -> None:
            assert host == "otel-collector"
            assert port == 4318 and timeout == 1.5 and context is tls_context

        def request(self, *_args: object, **_kwargs: object) -> None:
            return

        def getresponse(self) -> _Response:
            return _Response()

        def close(self) -> None:
            return

    tls_context = _TlsContext()
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_CERTIFICATE", "/pki/ca.crt")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE", "/pki/client.crt")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_CLIENT_KEY", "/pki/client.key")

    def _create_context(*, cafile: str | None) -> _TlsContext:
        calls.append((cafile, None, None))
        return tls_context

    monkeypatch.setattr(
        "ssra_core.telemetry.ssl.create_default_context",
        _create_context,
    )
    monkeypatch.setattr("ssra_core.telemetry.http.client.HTTPSConnection", _Connection)
    exporter = OtlpHttpTelemetryExporter(endpoint="https://otel-collector:4318", synchronous=True)
    assert exporter.emit_span(name="mtls.test", attributes={}) is True
    assert calls == [("/pki/ca.crt", None, None), (None, "/pki/client.crt", "/pki/client.key")]


def _turn_span(**changes: Any) -> dict[str, Any]:
    return build_genai_span_attributes(
        model="Sunbird/Sunflower-Qwen3.5-9B",
        channel=ChannelName.SMS,
        locale=LocaleCode.EN,
        intent="get_balance",
        tier=RiskTier.T1,
        **changes,
    ).to_otel_dict()


def test_a_turn_without_counted_tokens_sends_no_token_numbers_and_no_cost() -> None:
    counted = _turn_span(input_tokens=0, output_tokens=0)
    assert counted["gen_ai.usage.input_tokens"] == 0
    assert counted["ssra.cost.estimated_usd"] == 0.012
    for uncounted in (_turn_span(), _turn_span(input_tokens=12, cached_input_tokens=5)):
        assert not [name for name in uncounted if name.startswith("gen_ai.usage.output")]
        assert "ssra.cost.estimated_usd" not in uncounted
        assert None not in uncounted.values()
    assert not [name for name in _turn_span() if name.startswith("gen_ai.usage")]


def test_the_turn_span_names_the_plan_and_how_it_ended() -> None:
    span = _turn_span(
        plan_digest="a" * 64, plan_verdict="partial", plan_goal_count=2, plan_open_goal_count=1
    )
    assert {name: value for name, value in span.items() if name.startswith("ssra.plan")} == {
        "ssra.plan.digest": "a" * 64,
        "ssra.plan.verdict": "partial",
        "ssra.plan.goal_count": 2,
        "ssra.plan.open_goal_count": 1,
    }
    assert not [name for name in _turn_span() if name.startswith("ssra.plan")]
    complete = _turn_span(plan_verdict="complete", plan_goal_count=1, plan_open_goal_count=0)
    assert complete["ssra.plan.open_goal_count"] == 0


def test_a_goal_can_end_partly_resolved() -> None:
    span = build_agentic_cx_span_attributes(goal_id="goal_1", goal_outcome="partly_resolved")
    assert span.to_otel_dict()["ssra.cx.goal.outcome"] == "partly_resolved"
