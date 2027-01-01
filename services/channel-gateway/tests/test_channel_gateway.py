"""Tests for services/channel-gateway (WhatsApp HMAC, SMS GSM-7 vs UCS-2, and Phase 4 USSD 182-char menu engine)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

import pytest
from ssra_channel_gateway import (
    CHANNEL_PORT_REGISTRY,
    USSD_MAX_CHARS,
    compute_sms_segments,
    create_channel_gateway_app,
    get_channel_port,
    prepare_whatsapp_outbound_message,
    render_ussd_screen,
)
from ssra_channel_gateway.main import signed_webhook_headers
from ssra_testing import AsgiTestClient


def test_sms_segmentation_gsm7_vs_arabic_ucs2() -> None:
    en_metrics = compute_sms_segments("SSRA eTax filing is due by the 15th.")
    assert en_metrics["encoding"] == "GSM-7"
    assert en_metrics["per_segment_limit"] == 160
    assert en_metrics["segments"] == 1

    ar_metrics = compute_sms_segments(
        "هيئة إيرادات جنوب السودان: يتم التسجيل عبر بوابة الضرائب الرسمية"
    )
    assert ar_metrics["encoding"] == "UCS-2"
    assert ar_metrics["per_segment_limit"] == 70
    assert ar_metrics["segments"] == 1


def test_webhook_hmac_verification_and_deduplication() -> None:
    secret = "test-secret"
    client = AsgiTestClient(create_channel_gateway_app(webhook_secret=secret))
    payload = {
        "message_id": "wamid.001",
        "channel": "whatsapp",
        "sender_ref": "anon_hash_01",
        "text": "How do I get a TIN?",
        "locale": "en",
    }
    raw = json.dumps(payload).encode("utf-8")
    signed = signed_webhook_headers(raw, secret, sent_at=int(time.time()))

    r1 = client.post(
        "/v1/webhooks/inbound",
        content=raw,
        headers={**signed, "Content-Type": "application/json"},
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "normalised"
    assert r1.json()["cloud_event"]["specversion"] == "1.0"

    # Duplicate delivery is dropped
    r2 = client.post(
        "/v1/webhooks/inbound",
        content=raw,
        headers={**signed, "Content-Type": "application/json"},
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "deduplicated_drop"

    # Per-sender rate limiting blocks floods with 429 RATE_LIMITED
    limited_client = AsgiTestClient(
        create_channel_gateway_app(webhook_secret=secret, max_requests_per_sender=1)
    )
    p1 = {**payload, "message_id": "wamid.101"}
    raw1 = json.dumps(p1).encode("utf-8")
    assert (
        limited_client.post(
            "/v1/webhooks/inbound",
            content=raw1,
            headers=signed_webhook_headers(raw1, secret, sent_at=int(time.time())),
        ).status_code
        == 200
    )

    p2 = {**payload, "message_id": "wamid.102"}
    raw2 = json.dumps(p2).encode("utf-8")
    assert (
        limited_client.post(
            "/v1/webhooks/inbound",
            content=raw2,
            headers=signed_webhook_headers(raw2, secret, sent_at=int(time.time())),
        ).status_code
        == 429
    )


def test_phase4_ussd_deterministic_menu_182_char_limit_and_sms_followup() -> None:
    """Verify deterministic USSD 182-char menu, SMS follow-up, STOP/START consent, and channel middleware."""
    client = AsgiTestClient(create_channel_gateway_app())

    for opt in (
        "",
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "9",
        "1*9",
        "2*9",
        "5*9",
        "6*9",
        "7*9",
        "6*0",
        "7*0",
        "0",
        "99",
    ):
        for u_loc in ("en", "pga"):
            screen = render_ussd_screen(session_id="ussd_01", ussd_input=opt, locale=u_loc)
            assert len(screen.screen_text) <= USSD_MAX_CHARS

    # Topic screens 1..7 stay open as CON for in-session *9 follow-up; 1*9 / 5*9 / 6*9 / 7*9 terminate with SMS delivery
    for topic_opt in ("1", "2", "3", "4", "5", "6", "7"):
        assert render_ussd_screen(session_id="ussd_01", ussd_input=topic_opt).response_type == "CON"

    r_ep_en = render_ussd_screen(session_id="ussd_01", ussd_input="6", locale="en")
    assert r_ep_en.screen_text == (
        "CON E-Permit is free pre-arrival. Only MoFP grants exemptions via "
        "https://eservices.gov.ss/; SSRA issues 3-month No Objection. Press 9 or 0."
    )
    r_ep_sms = render_ussd_screen(session_id="ussd_01", ussd_input="6*9", locale="en")
    assert r_ep_sms.send_sms_followup is True
    assert r_ep_sms.screen_text == (
        "END Official E-Permit & MoFP Exemption link (https://eservices.gov.ss/). "
        "SMS delivery is not available yet."
    )

    r_rb_en = render_ussd_screen(session_id="ussd_01", ussd_input="7", locale="en")
    assert "cash" in r_rb_en.screen_text.lower() or "roadblock" in r_rb_en.screen_text.lower()
    r_rb_pga = render_ussd_screen(session_id="ussd_01", ussd_input="7", locale="pga")
    assert "kaash" in r_rb_pga.screen_text.lower()
    assert len(r_rb_pga.screen_text) <= USSD_MAX_CHARS

    r_tin_sms = render_ussd_screen(session_id="ussd_01", ussd_input="1*9", locale="en")
    assert r_tin_sms.send_sms_followup is True
    assert r_tin_sms.response_type == "END"
    assert r_tin_sms.screen_text == (
        "END Official TIN Registration link (https://etax.nra.gov.ss/). "
        "SMS delivery is not available yet."
    )

    r_cust_pga = render_ussd_screen(session_id="ussd_01", ussd_input="5*9", locale="pga")
    assert r_cust_pga.send_sms_followup is True
    assert r_cust_pga.response_type == "END"
    assert (
        r_cust_pga.screen_text
        == "END Rabit Jamarik ($500) (https://customs.eservices.gov.ss/). SMS ma fi hassa."
    )

    r_cb_en = render_ussd_screen(session_id="ussd_01", ussd_input="1*0", locale="en")
    assert r_cb_en.response_type == "END"
    assert "TIN Registration" in r_cb_en.screen_text

    r_cb_pga = render_ussd_screen(session_id="ussd_01", ussd_input="5*0", locale="pga")
    assert r_cb_pga.response_type == "END"
    assert "Jamarik ($500)" in r_cb_pga.screen_text

    r_timeout_pga = render_ussd_screen(
        session_id="ussd_01", ussd_input="1", elapsed_seconds=150, locale="pga"
    )
    assert r_timeout_pga.response_type == "END"
    assert len(r_timeout_pga.screen_text) <= USSD_MAX_CHARS

    # Option 9 triggers SMS follow-up
    r_sms = client.post(
        "/v1/ussd/session",
        json={"session_id": "ussd_01", "ussd_input": "1*9", "elapsed_seconds": 15},
    )
    assert r_sms.status_code == 200
    assert r_sms.json()["send_sms_followup"] is True
    assert r_sms.json()["char_length"] <= 182

    # Operator timeout (> 120s) terminates cleanly
    r_timeout = client.post(
        "/v1/ussd/session",
        json={"session_id": "ussd_01", "ussd_input": "1", "elapsed_seconds": 150},
    )
    assert r_timeout.status_code == 200
    assert r_timeout.json()["response_type"] == "END"

    # Juba Arabic (pga) & Dinka (din) USSD menu & STOP/START webhook opt-out tracking + RFC 9457 422
    r_pga = client.post(
        "/v1/ussd/session",
        json={"session_id": "ussd_pga", "ussd_input": "", "locale": "pga"},
    )
    assert r_pga.status_code == 200
    assert "Qaima ta SSRA" in r_pga.json()["screen_text"]

    r_din = client.post(
        "/v1/ussd/session",
        json={"session_id": "ussd_din", "ussd_input": "", "locale": "din"},
    )
    assert r_din.status_code == 200
    assert "SSRA Official Menu" in r_din.json()["screen_text"]
    assert r_din.json()["char_length"] <= 182

    r_stop = client.post(
        "/v1/webhooks/inbound",
        json={
            "message_id": "sms_stop_1",
            "channel": "sms",
            "sender_ref": "sender_opt_01",
            "text": "STOP",
            "locale": "en",
        },
    )
    assert r_stop.status_code == 200
    assert r_stop.json()["consent_action"] == "OPTED_OUT"
    assert r_stop.json()["sender_opted_out"] is True

    r_start = client.post(
        "/v1/webhooks/inbound",
        json={
            "message_id": "sms_start_1",
            "channel": "sms",
            "sender_ref": "sender_opt_01",
            "text": "START",
            "locale": "en",
        },
    )
    assert r_start.status_code == 200
    assert r_start.json()["consent_action"] == "OPTED_IN"
    assert r_start.json()["sender_opted_out"] is False

    r_val_err = client.post("/v1/ussd/session", json={"unknown": 1})
    assert r_val_err.status_code == 422
    assert r_val_err.headers["content-type"].startswith("application/problem+json")

    r_bad_host = client.post("/v1/ussd/session", headers={"Host": "evil.com/path?"}, json={})
    assert r_bad_host.status_code == 400

    r_oversize = client.post("/v1/ussd/session", content=b"x" * 1_050_000)
    assert r_oversize.status_code == 413

    r_chunked_oversize = client.post(
        "/v1/ussd/session",
        content=(b"x" * 600_000 for _ in range(2)),
    )
    assert r_chunked_oversize.status_code == 413


def test_whatsapp_24h_service_window_and_template_consent_gate() -> None:
    from datetime import UTC, datetime, timedelta

    import pytest
    from ssra_core import SSRAError

    now = datetime(2026, 10, 16, 12, 0, tzinfo=UTC)

    # 1. Within 24h window: free service reply + anti-impersonation footer attached
    in_window = prepare_whatsapp_outbound_message(
        recipient_ref="sub_01",
        body_text="Your PAYE filing is due on day 15.",
        last_inbound_at=now - timedelta(hours=2),
        opt_in_consent_active=False,
        now=now,
    )
    assert in_window.within_24h_window is True
    assert in_window.estimated_cost_usd == 0.0
    assert "https://etax.nra.gov.ss/" in in_window.formatted_body

    # 2. Outside 24h window without consent is blocked
    with pytest.raises(SSRAError):
        prepare_whatsapp_outbound_message(
            recipient_ref="sub_01",
            body_text="Reminder",
            last_inbound_at=now - timedelta(hours=30),
            opt_in_consent_active=False,
            template_id="ssra_filing_reminder_v1",
            now=now,
        )

    # 3. Outside 24h window with consent + approved template succeeds
    out_window = prepare_whatsapp_outbound_message(
        recipient_ref="sub_01",
        body_text="Monthly PAYE reminder.",
        last_inbound_at=now - timedelta(hours=30),
        opt_in_consent_active=True,
        template_id="ssra_filing_reminder_v1",
        now=now,
    )
    assert out_window.within_24h_window is False
    assert out_window.estimated_cost_usd == 0.014

    # 4. All 6 channels registered in CHANNEL_PORT_REGISTRY with capability bounds
    from ssra_core import Answer, AnswerSegment, ChannelName

    sample_ans = Answer(
        segments=[
            AnswerSegment(text="Official portal is https://etax.nra.gov.ss/", citation_ids=[])
        ],
        citations=[],
        numbers=[],
        is_estimate=False,
        abstained=False,
    )
    assert len(CHANNEL_PORT_REGISTRY) == 6
    for ch in ChannelName:
        port = get_channel_port(ch)
        formatted = port.format_outbound(sample_ans)
        assert formatted["channel"] == ch.value


def test_sms_and_ivr_adapters_never_cut_a_figure() -> None:
    """AUD-041: whole sentences within the channel limit; IVR speaks three, framed and plain text."""
    from ssra_core import Answer, AnswerSegment, ChannelName

    long_answer = Answer(
        segments=[
            AnswerSegment(text="Your PAYE for this month is 25,000 SSP. "),
            AnswerSegment(
                text="File the return through the e-Tax portal by the 15th day of the following month. "
            ),
            AnswerSegment(
                text="Pay only through a designated bank. Keep the receipt. Never pay cash."
            ),
        ],
        is_estimate=True,
    )
    sms = get_channel_port(ChannelName.SMS).format_outbound(long_answer)
    assert len(sms["text"]) <= 160
    assert sms["text"].endswith("...")
    assert "25,000 SSP" in sms["text"]
    ivr = get_channel_port(ChannelName.VOICE).format_outbound(long_answer)
    assert ivr["content_type"] == "text/plain"
    assert ivr["ssml_or_text"].startswith("Estimate only. Your PAYE for this month is 25,000 SSP.")
    assert ivr["ssml_or_text"].endswith("Pay only through a designated bank.")
    assert ivr["omitted_sentences"] == 2


def test_channel_gateway_fails_closed_without_reference_mode_and_bounds_opt_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify channel gateway fails closed outside explicit reference mode and bounds opted-out senders."""
    from ssra_channel_gateway.main import MAX_TRACKED_SENDERS

    with pytest.raises(ValueError, match="require_signature=True"):
        create_channel_gateway_app(require_signature=True)
    with pytest.raises(ValueError, match="require_signature=True"):
        create_channel_gateway_app(
            require_signature=True,
            webhook_secret="ssra-dev-webhook-key",
        )

    app = create_channel_gateway_app()
    client = AsgiTestClient(app)

    monkeypatch.delenv("SSRA_RUNTIME_MODE", raising=False)
    prod_res = client.get("/healthz")
    assert prod_res.status_code == 503
    assert prod_res.json()["code"] == "UPSTREAM_UNAVAILABLE"

    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    ref_res = client.get("/healthz")
    assert ref_res.status_code == 200
    assert ref_res.headers.get("x-ssra-runtime-mode") == "reference"

    # Accepted opt-out entries are preserved even when registry hits MAX_TRACKED_SENDERS
    for i in range(MAX_TRACKED_SENDERS):
        payload = {
            "message_id": f"opt_{i}",
            "channel": "sms",
            "sender_ref": f"sender_{i}",
            "text": "STOP",
            "locale": "en",
        }
        r = client.post("/v1/webhooks/inbound", json=payload)
        assert r.status_code == 200
        assert r.json()["consent_action"] == "OPTED_OUT"

    over_cap = client.post(
        "/v1/webhooks/inbound",
        json={
            "message_id": "opt_over_cap",
            "channel": "sms",
            "sender_ref": "sender_overflow",
            "text": "STOP",
            "locale": "en",
        },
    )
    assert over_cap.status_code == 503

    # Previously accepted opt-out stays preserved and overflow sender was not marked seen
    check_first = client.post(
        "/v1/webhooks/inbound",
        json={
            "message_id": "followup_0",
            "channel": "sms",
            "sender_ref": "sender_0",
            "text": "hello",
            "locale": "en",
        },
    )
    assert check_first.status_code == 200
    assert check_first.json()["sender_opted_out"] is True


def test_reference_mode_webhook_key_is_shared_in_the_process_and_not_in_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ssra_channel_gateway import main

    for name in ("SSRA_ENV", "APP_ENV", "SSRA_CHANNEL_WEBHOOK_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("SSRA_CHANNEL_WEBHOOK_SECRET_FILE", raising=False)
    payload = _webhook_body()

    def _status(key: str) -> int:
        client = AsgiTestClient(create_channel_gateway_app())
        headers = signed_webhook_headers(payload, key, sent_at=int(time.time()))
        return client.post("/v1/webhooks/inbound", content=payload, headers=headers).status_code

    assert _status("ssra-dev-webhook-key") == 401
    process_key = main._PROCESS_WEBHOOK_KEY  # pyright: ignore[reportPrivateUsage]
    assert _status(process_key) == 200


def test_p0_webhook_production_secret_and_timestamp_replay_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ssra_channel_gateway.main import verify_webhook_hmac

    monkeypatch.setenv("SSRA_ENV", "production")
    monkeypatch.delenv("SSRA_CHANNEL_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("SSRA_CHANNEL_WEBHOOK_SECRET_FILE", raising=False)
    with pytest.raises(ValueError, match="webhook_secret"):
        create_channel_gateway_app()

    secret = "w" * 32
    monkeypatch.setenv("SSRA_CHANNEL_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "reference")
    payload = (
        b'{"message_id":"ts_1","channel":"whatsapp","sender_ref":"s1","text":"hi","locale":"en"}'
    )
    ts_now = str(int(time.time()))
    ts_stale = str(int(ts_now) - 600)
    sig_ok = (
        "sha256="
        + hmac.new(
            secret.encode("utf-8"), f"{ts_now}.".encode("ascii") + payload, hashlib.sha256
        ).hexdigest()
    )
    sig_stale = (
        "sha256="
        + hmac.new(
            secret.encode("utf-8"), f"{ts_stale}.".encode("ascii") + payload, hashlib.sha256
        ).hexdigest()
    )
    assert verify_webhook_hmac(payload, sig_ok, secret, timestamp_header=ts_now) is True
    assert verify_webhook_hmac(payload, sig_stale, secret, timestamp_header=ts_stale) is False
    assert verify_webhook_hmac(payload, sig_ok, secret, timestamp_header=ts_stale) is False
    assert verify_webhook_hmac(payload, sig_ok, secret, timestamp_header="9" * 5000) is False

    app = create_channel_gateway_app(require_signature=True)
    client = AsgiTestClient(app)
    assert client.post("/v1/webhooks/inbound", content=payload).status_code == 401
    assert (
        client.post(
            "/v1/webhooks/inbound",
            content=payload,
            headers={"X-Hub-Signature-256": sig_stale, "X-Hub-Timestamp": ts_stale},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/v1/webhooks/inbound",
            content=payload,
            headers={"X-Hub-Signature-256": sig_ok, "X-Hub-Timestamp": ts_stale},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/v1/webhooks/inbound",
            content=payload,
            headers={"X-Hub-Signature-256": sig_ok, "X-Hub-Timestamp": ts_now},
        ).status_code
        == 200
    )


@pytest.mark.parametrize("stated", [None, "", " ", "soon", "-5", "1" * 13, "²"])
def test_a_signed_message_without_a_usable_time_is_refused(stated: str | None) -> None:
    secret = "w" * 32
    payload = _webhook_body()
    client = AsgiTestClient(create_channel_gateway_app(webhook_secret=secret))
    for signed in (payload, (stated or "").strip().encode() + b"." + payload):
        signature = "sha256=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        headers = {b"X-Hub-Signature-256": signature.encode()}
        if stated is not None:
            headers[b"X-Hub-Timestamp"] = stated.encode("latin-1")
        answer = client.post("/v1/webhooks/inbound", content=payload, headers=headers)
        assert answer.status_code == 401


def test_a_message_sent_again_later_is_refused_although_its_id_is_forgotten() -> None:
    from ssra_channel_gateway.main import verify_webhook_hmac

    payload, secret, sent = _webhook_body(), "w" * 32, 1_800_000_000
    headers = signed_webhook_headers(payload, secret, sent_at=sent)

    def accepted(after: int) -> bool:
        return verify_webhook_hmac(
            payload,
            headers["X-Hub-Signature-256"],
            secret,
            timestamp_header=headers["X-Hub-Timestamp"],
            now_epoch=sent + after,
        )

    assert [accepted(after) for after in (0, 300, 301, -301)] == [True, True, False, False]


def _inbound(client: AsgiTestClient, message_id: str, text: str, sender: str) -> Any:
    return client.post(
        "/v1/webhooks/inbound",
        json={
            "message_id": message_id,
            "channel": "sms",
            "sender_ref": sender,
            "text": text,
            "locale": "en",
        },
    )


def test_opt_out_is_recorded_even_when_the_sender_is_over_the_rate_limit() -> None:
    client = AsgiTestClient(create_channel_gateway_app(max_requests_per_sender=2))
    sender = "+211912000001"
    assert [_inbound(client, f"m{i}", "hello", sender).status_code for i in range(3)] == [
        200,
        200,
        429,
    ]

    stop = _inbound(client, "stop_1", "STOP", sender)
    assert stop.status_code == 200
    assert stop.json()["consent_action"] == "OPTED_OUT"
    assert stop.json()["sender_opted_out"] is True

    limited = _inbound(client, "m4", "hello", sender)
    assert limited.status_code == 429
    assert sender not in limited.text


def test_a_flood_of_new_senders_does_not_reset_a_blocked_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ssra_channel_gateway.main.MAX_TRACKED_SENDERS", 3)
    client = AsgiTestClient(create_channel_gateway_app(max_requests_per_sender=2))
    for i, expected in enumerate((200, 200, 429)):
        assert _inbound(client, f"b{i}", "hello", "blocked").status_code == expected
    for i in range(6):
        assert _inbound(client, f"n{i}", "hello", f"new_{i}").status_code == 200
    assert _inbound(client, "b9", "hello", "blocked").status_code == 429


def test_when_every_tracked_sender_is_blocked_a_new_one_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ssra_channel_gateway.main.MAX_TRACKED_SENDERS", 2)
    client = AsgiTestClient(
        create_channel_gateway_app(max_requests_per_sender=1, rate_limit_window_seconds=1.0)
    )
    assert _inbound(client, "a1", "hello", "first").status_code == 200
    assert _inbound(client, "b1", "hello", "second").status_code == 200
    assert _inbound(client, "c1", "hello", "third").status_code == 429
    assert _inbound(client, "a2", "hello", "first").status_code == 429
    assert _inbound(client, "c2", "STOP", "third").json()["consent_action"] == "OPTED_OUT"
    time.sleep(1.05)
    assert _inbound(client, "d1", "hello", "fourth").status_code == 200


def test_half_a_surrogate_pair_is_a_client_error() -> None:
    client = AsgiTestClient(create_channel_gateway_app())
    body = {"message_id": "s1", "channel": "sms", "sender_ref": "\ud83d", "text": "hello"}
    response = client.post(
        "/v1/webhooks/inbound",
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422


def test_per_sender_limit_is_a_moving_window_and_not_a_lifetime_quota() -> None:
    client = AsgiTestClient(
        create_channel_gateway_app(max_requests_per_sender=1, rate_limit_window_seconds=1.0)
    )
    assert _inbound(client, "w1", "hello", "sender_window").status_code == 200
    assert _inbound(client, "w2", "hello", "sender_window").status_code == 429
    assert _inbound(client, "w3", "hello", "someone_else").status_code == 200
    time.sleep(1.05)
    # The provider redelivers the refused message, and it is now accepted.
    assert _inbound(client, "w2", "hello", "sender_window").status_code == 200


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("STOP", "OPTED_OUT"),
        ("stop.", "OPTED_OUT"),
        (" Stop! ", "OPTED_OUT"),
        ("STOP ALL", "OPTED_OUT"),
        ("stop-all", "OPTED_OUT"),
        ("STOPALL", "OPTED_OUT"),
        ("Unsubscribe.", "OPTED_OUT"),
        ("Where do I stop for customs?", None),
        ("STOP the penalty on my account", None),
        ("", None),
    ],
)
def test_opt_out_wording_variants(text: str, action: str | None) -> None:
    client = AsgiTestClient(create_channel_gateway_app())
    res = _inbound(client, "variant", text, "sender_variant")
    assert res.status_code == 200
    assert res.json()["consent_action"] == action
    assert res.json()["sender_opted_out"] is (action == "OPTED_OUT")


def _webhook_body(**overrides: Any) -> bytes:
    body = {"message_id": "bad", "channel": "sms", "sender_ref": "s", "text": "hi", "locale": "en"}
    return json.dumps(body | overrides).encode("utf-8")


@pytest.mark.parametrize(
    "content",
    [
        _webhook_body(text="x" * 4097),
        _webhook_body(locale="fr"),
        _webhook_body(channel="fax"),
        _webhook_body(text="\ud800"),
        b"not json",
        b"\xff\xfe",
        b"[]",
        b"",
    ],
)
def test_malformed_webhook_body_is_a_422_problem(content: bytes) -> None:
    client = AsgiTestClient(create_channel_gateway_app())
    res = client.post("/v1/webhooks/inbound", content=content)
    assert res.status_code == 422
    assert res.headers["content-type"].startswith("application/problem+json")
    assert res.json()["code"] == "VALIDATION_FAILED"


def test_non_ascii_signature_and_negative_ussd_time_are_client_errors() -> None:
    client = AsgiTestClient(create_channel_gateway_app())
    forged = client.post(
        "/v1/webhooks/inbound",
        content=_webhook_body(),
        headers={b"X-Hub-Signature-256": "sha256=\u00e9".encode("latin-1")},
    )
    assert forged.status_code == 401
    ussd = client.post("/v1/ussd/session", json={"session_id": "s", "elapsed_seconds": -1})
    assert ussd.status_code == 422


def test_the_thread_id_of_a_message_does_not_hold_the_senders_number() -> None:
    """The audit log and the traces store the thread id (ADR-047)."""

    def thread_of(client: AsgiTestClient, message_id: str, sender: str, channel: str) -> str:
        body = {
            "message_id": message_id,
            "channel": channel,
            "sender_ref": sender,
            "text": "What is VAT?",
            "locale": "en",
        }
        response = client.post("/v1/webhooks/inbound", json=body)
        assert response.status_code == 200
        return response.json()["cloud_event"]["subject"]

    client = AsgiTestClient(create_channel_gateway_app(webhook_secret="a" * 40))
    first = thread_of(client, "n1", "+211912345678", "sms")
    assert "912345678" not in first
    assert thread_of(client, "n2", "+211912345678", "sms") == first, "the conversation goes on"
    assert thread_of(client, "n3", "+211912345679", "sms") != first
    assert thread_of(client, "n4", "+211912345678", "whatsapp") != first
    # Without the key, someone who knows the number cannot work the id out.
    other = AsgiTestClient(create_channel_gateway_app(webhook_secret="b" * 40))
    assert thread_of(other, "n5", "+211912345678", "sms") != first
