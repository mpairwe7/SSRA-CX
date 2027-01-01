"""Unit and Hypothesis property tests for ssra_core."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from ssra_core import (
    ChannelBulkhead,
    ChannelName,
    CircuitState,
    McpErrorCode,
    SSRAError,
    UpstreamCircuitBreaker,
    compute_monthly_filing_deadline,
    execute_with_idempotent_retry,
    expand_ssra_nra_synonyms,
    fiscal_year_for_date,
    is_within_juba_office_hours,
    new_id,
    new_uuid7,
    normalise_authority_mentions,
    own_language_first,
)


@given(
    ts1=st.integers(min_value=1, max_value=2**47 - 2),
    delta=st.integers(min_value=1, max_value=10_000_000),
)
def test_uuid7_monotonic_timestamp_ordering(ts1: int, delta: int) -> None:
    u1 = new_uuid7(ts1)
    u2 = new_uuid7(ts1 + delta)
    assert u1.version == 7
    assert u2.version == 7
    assert str(u1) < str(u2)


@given(
    year=st.integers(min_value=2022, max_value=2035),
    month=st.integers(min_value=1, max_value=12),
    due_day=st.integers(min_value=1, max_value=28),
)
def test_compute_monthly_filing_deadline_never_lands_on_weekend(
    year: int, month: int, due_day: int
) -> None:
    deadline = compute_monthly_filing_deadline(year, month, due_day)
    assert deadline.tzinfo is not None
    offset = deadline.utcoffset()
    assert offset is not None
    assert offset.total_seconds() == 7200  # Africa/Juba UTC+02:00 (since Feb 2021)
    assert deadline.weekday() < 5  # Monday (0) .. Friday (4)


def test_juba_office_hours_and_fiscal_year() -> None:
    # Monday 2026-10-19 07:00 UTC == 09:00 Africa/Juba (open)
    mon_open = datetime(2026, 10, 19, 7, 0, tzinfo=UTC)
    assert is_within_juba_office_hours(mon_open) is True

    # Saturday 2026-10-17 09:00 UTC (closed)
    sat_closed = datetime(2026, 10, 17, 9, 0, tzinfo=UTC)
    assert is_within_juba_office_hours(sat_closed) is False

    assert fiscal_year_for_date(date(2026, 6, 30)) == "2025/2026"
    assert fiscal_year_for_date(date(2026, 7, 1)) == "2026/2027"

    december_due = compute_monthly_filing_deadline(2026, 12)
    assert december_due.year == 2027
    assert december_due.month == 1


def test_nra_ssra_synonyms_and_errors() -> None:
    expanded = expand_ssra_nra_synonyms("How do I get an NRA TIN certificate?")
    assert "SSRA" in expanded
    preserved = normalise_authority_mentions("Visit https://etax.nra.gov.ss to register with NRA")
    assert "https://etax.nra.gov.ss" in preserved
    assert "SSRA (NRA)" in preserved

    err = SSRAError(McpErrorCode.STEP_UP_REQUIRED, "Fresh OTP required", status_code=403)
    problem = err.to_problem_details(instance="/v1/tcc/request", trace_id="tr_123")
    assert problem.status == 403
    assert problem.code == McpErrorCode.STEP_UP_REQUIRED
    assert new_id("thr").startswith("thr_")


def test_circuit_breaker_idempotent_retries_and_channel_bulkhead() -> None:
    """Verify UpstreamCircuitBreaker, HALF_OPEN probe release, idempotent retries, and ChannelBulkhead."""
    import pytest

    cb = UpstreamCircuitBreaker(upstream_name="etax", failure_threshold=2)
    assert cb.state == CircuitState.CLOSED
    cb.record_failure()
    cb.record_failure()
    assert cb.state == CircuitState.OPEN

    with pytest.raises(SSRAError) as cb_exc:
        cb.call(lambda: "ok")
    assert cb_exc.value.code == McpErrorCode.UPSTREAM_UNAVAILABLE
    cb.release_half_open_probe()

    # Idempotent retry retries up to max_attempts; non-idempotent never retries
    calls = 0

    def _flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 2:
            raise RuntimeError("transient")
        return "recovered"

    val, attempts = execute_with_idempotent_retry(_flaky, is_idempotent=True, max_attempts=3)
    assert val == "recovered"
    assert attempts == 2

    non_idem_calls = 0

    def _fail_non_idem() -> str:
        nonlocal non_idem_calls
        non_idem_calls += 1
        raise RuntimeError("write error")

    with pytest.raises(RuntimeError):
        execute_with_idempotent_retry(_fail_non_idem, is_idempotent=False, max_attempts=3)
    assert non_idem_calls == 1

    bulkhead = ChannelBulkhead(max_concurrent_per_channel=1)
    bulkhead.acquire(ChannelName.WHATSAPP)
    with pytest.raises(SSRAError) as bh_exc:
        bulkhead.acquire(ChannelName.WHATSAPP)
    assert bh_exc.value.code == McpErrorCode.RATE_LIMITED
    bulkhead.release(ChannelName.WHATSAPP)


def test_feature_flag_engine_cohort_bucketing_and_agentic_cx_telemetry() -> None:
    """Verify deterministic feature-flag bucketing, validation, shared overrides, and Agentic CX OTel attributes."""
    import os
    import tempfile

    import pytest
    from ssra_core import (
        FeatureFlagEngine,
        LocaleCode,
        build_agentic_cx_span_attributes,
        compute_deterministic_flag_bucket,
    )

    tmp_dir = Path(tempfile.gettempdir()) / f"ssra_flag_test_{os.getpid()}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    b1 = compute_deterministic_flag_bucket("FF_AUTONOMOUS_GOAL_PLANNER", "sub_taxpayer_amina_01")
    b2 = compute_deterministic_flag_bucket("FF_AUTONOMOUS_GOAL_PLANNER", "sub_taxpayer_amina_01")
    assert b1 == b2
    assert 0 <= b1 < 100

    with pytest.raises(FileNotFoundError):
        FeatureFlagEngine(config_path=tmp_dir / "missing.yaml")

    bad_yaml = tmp_dir / "bad.yaml"
    bad_yaml.write_text("flags: [1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(ValueError):
        FeatureFlagEngine(config_path=bad_yaml)

    bad_entry_yaml = tmp_dir / "bad_entry.yaml"
    bad_entry_yaml.write_text("flags:\n  FF_BAD: 'not_a_dict'\n", encoding="utf-8")
    with pytest.raises(ValueError):
        FeatureFlagEngine(config_path=bad_entry_yaml)

    eng = FeatureFlagEngine(shared_override_path=tmp_dir / "overrides.json")
    assert len(eng.list_rules()) >= 6
    try:
        full_eval = eng.evaluate(
            "FF_AUTONOMOUS_GOAL_PLANNER",
            subject_ref="sub_taxpayer_amina_01",
            channel="web",
            locale="pga",
        )
        assert full_eval.active is True
        assert full_eval.reason == "FULL_ROLLOUT"

        eng.set_flag_override("FF_AUTONOMOUS_GOAL_PLANNER", enabled=False, rollout_pct=0)
        disabled_eval = eng.evaluate(
            "FF_AUTONOMOUS_GOAL_PLANNER", subject_ref="sub_taxpayer_amina_01"
        )
        assert disabled_eval.active is False
        assert disabled_eval.reason == "FLAG_DISABLED"

        # Test unknown flag, channel exclusion, locale exclusion, and partial cohort percentage
        assert eng.get_rule("FF_AUTONOMOUS_GOAL_PLANNER") is not None
        assert eng.evaluate("FF_NONEXISTENT_FLAG").reason == "FLAG_NOT_REGISTERED"
        eng.set_flag_override(
            "FF_CUSTOM_CANARY",
            enabled=True,
            rollout_pct=50,
            allowed_channels=["web"],
            allowed_locales=["en"],
        )
        assert (
            eng.evaluate("FF_CUSTOM_CANARY", channel="ussd", locale="en").reason
            == "CHANNEL_EXCLUDED:ussd"
        )
        assert (
            eng.evaluate("FF_CUSTOM_CANARY", channel="web", locale="ar").reason
            == "LOCALE_EXCLUDED:ar"
        )
        canary_res = eng.evaluate(
            "FF_CUSTOM_CANARY",
            subject_ref="sub_taxpayer_amina_01",
            channel="web",
            locale="en",
        )
        assert canary_res.reason in ("COHORT_INCLUDED", "COHORT_BUCKET_OUTSIDE_PCT")

        # QA-G2: Tampered or corrupted shared override file is rejected by HMAC-SHA256 verification
        override_file = tmp_dir / "overrides.json"
        prior_mtime_ns = override_file.stat().st_mtime_ns
        override_file.write_text(
            '{"overrides": {"FF_AUTONOMOUS_GOAL_PLANNER": {"enabled": false, "rollout_pct": 0}}, "hmac_sha256": "deadbeef"}',
            encoding="utf-8",
        )
        os.utime(override_file, ns=(prior_mtime_ns, prior_mtime_ns))
        assert (
            eng.evaluate("FF_AUTONOMOUS_GOAL_PLANNER", subject_ref="sub_taxpayer_amina_01").active
            is True
        )
    finally:
        eng.reset_flag_override()

    cx_span = build_agentic_cx_span_attributes(
        goal_id="goal_get_balance",
        goal_step_count=2,
        goal_outcome="autonomous_resolved",
        eq_emotion="frustrated",
        eq_intensity=0.72,
        eq_frustration_velocity=0.50,
        eq_tone_adapted=True,
        language_state="CODE_SWITCHING",
        locale=LocaleCode.PGA,
        handoff_clean=True,
    )
    otel = cx_span.to_otel_dict()
    assert otel["ssra.cx.goal.step_count"] == 2
    assert otel["ssra.cx.eq.emotion"] == "frustrated"
    assert otel["ssra.cx.language.locale"] == "pga"


def test_feature_flag_engine_rejects_malformed_shared_override_envelopes(tmp_path: Path) -> None:
    """Invalid shared override content must clear cached overrides and restore reviewed defaults."""
    import hashlib
    import hmac
    import json

    from ssra_core import FeatureFlagEngine

    override_file = tmp_path / "overrides.json"
    engine = FeatureFlagEngine(shared_override_path=override_file)

    def assert_rejected(raw_override: str) -> None:
        engine.set_flag_override("FF_AUTONOMOUS_GOAL_PLANNER", enabled=False, rollout_pct=0)
        override_file.write_text(raw_override, encoding="utf-8")
        assert engine.evaluate("FF_AUTONOMOUS_GOAL_PLANNER").active is True

    def signed_envelope(overrides: object) -> str:
        canonical = json.dumps(overrides, sort_keys=True, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(engine.salt.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
        return json.dumps({"overrides": overrides, "hmac_sha256": signature})

    try:
        assert_rejected("{")
        assert_rejected("[]")
        assert_rejected('{"overrides": []}')
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": []}))
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"allowed_channels": None}}))
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"name": 1}}))
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"description": []}}))
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"enabled": "false"}}))
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"rollout_pct": True}}))
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"rollout_pct": 101}}))
        assert_rejected(signed_envelope({"": {}}))
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"unreviewed_field": True}}))
        assert_rejected(
            signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"allowed_channels": "web"}})
        )
        assert_rejected(
            signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"allowed_channels": ["unreviewed"]}})
        )
        assert_rejected(signed_envelope({"FF_AUTONOMOUS_GOAL_PLANNER": {"allowed_locales": "en"}}))
        overflowing_overrides = {"FF_AUTONOMOUS_GOAL_PLANNER": {"rollout_pct": float("inf")}}
        overflowing_canonical = json.dumps(
            overflowing_overrides, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        overflowing_signature = hmac.new(
            engine.salt.encode("utf-8"), overflowing_canonical, hashlib.sha256
        ).hexdigest()
        assert_rejected(
            '{"overrides":{"FF_AUTONOMOUS_GOAL_PLANNER":{"rollout_pct":1e999}},'
            f'"hmac_sha256":"{overflowing_signature}"}}'
        )
    finally:
        engine.reset_flag_override()


def test_feature_flag_engine_accepts_strictly_valid_shared_override(tmp_path: Path) -> None:
    """A signed, fully typed override applies its reviewed cohort and percentage values."""
    import hashlib
    import hmac
    import json

    from ssra_core import FeatureFlagEngine

    override_file = tmp_path / "overrides.json"
    engine = FeatureFlagEngine(shared_override_path=override_file)
    overrides = {
        "FF_STRICT_SHARED_OVERRIDE": {
            "name": "FF_STRICT_SHARED_OVERRIDE",
            "description": "Strict shared override test fixture",
            "enabled": True,
            "rollout_pct": 100,
            "allowed_channels": ["web"],
            "allowed_locales": ["en"],
        }
    }
    canonical = json.dumps(overrides, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(engine.salt.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    override_file.write_text(
        json.dumps({"overrides": overrides, "hmac_sha256": signature}), encoding="utf-8"
    )

    try:
        evaluation = engine.evaluate(
            "FF_STRICT_SHARED_OVERRIDE",
            subject_ref="sub_test_strict_override",
            channel="web",
            locale="en",
        )
        rule = engine.get_rule("FF_STRICT_SHARED_OVERRIDE")
        assert evaluation.active is True
        assert evaluation.reason == "FULL_ROLLOUT"
        assert rule is not None
        assert rule.description == "Strict shared override test fixture"
        assert rule.allowed_channels == ("web",)
        assert rule.allowed_locales == ("en",)
    finally:
        engine.reset_flag_override()


def test_flag_overrides_need_the_deployment_secret_outside_reference_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ssra_core import FeatureFlagEngine

    flag = "FF_AUTONOMOUS_GOAL_PLANNER"
    override_file = tmp_path / "overrides.json"
    # Signed with the salt that is published in ai/policies/feature-flags.yaml.
    FeatureFlagEngine(shared_override_path=override_file).set_flag_override(flag, enabled=False)
    assert FeatureFlagEngine(shared_override_path=override_file).evaluate(flag).active is False

    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    production = FeatureFlagEngine(shared_override_path=override_file)
    assert production.evaluate(flag).active is True
    with pytest.raises(RuntimeError, match="SSRA_FLAG_HMAC_SECRET"):
        production.set_flag_override(flag, enabled=False)
    assert production.evaluate(flag).active is True

    secret_file = tmp_path / "flag_hmac_secret"
    monkeypatch.setenv("SSRA_FLAG_HMAC_SECRET_FILE", str(secret_file))
    assert production.evaluate(flag).active is True  # the file does not exist yet
    secret_file.write_text("f" * 32, encoding="utf-8")
    production.set_flag_override(flag, enabled=False)
    assert FeatureFlagEngine(shared_override_path=override_file).evaluate(flag).active is False
    monkeypatch.setenv("SSRA_FLAG_HMAC_SECRET", "g" * 32)
    assert FeatureFlagEngine(shared_override_path=override_file).evaluate(flag).active is True


@pytest.mark.parametrize(
    ("versions", "language", "expected"),
    [
        (["pga", "ar", "en"], "en", ["en", "ar", "pga"]),
        (["zne", "en", "pga"], "pga", ["pga", "en", "zne"]),
        # The English original may stay first, because it says more than a translation.
        (["en", "pga", "ar"], "ar", ["en", "pga", "ar"]),
        (["ar", "pga"], "ar", ["ar", "pga"]),
        (["pga", "ar"], "en", ["pga", "ar"]),
    ],
)
def test_no_translation_for_other_readers_stands_above_the_own_version(
    versions: list[str], language: str, expected: list[str]
) -> None:
    order = own_language_first([("Sec-1", version) for version in versions], language)
    assert [versions[place] for place in order] == expected


def test_each_section_keeps_its_place_when_its_versions_change_places() -> None:
    sections = [("Sec-1", "pga"), ("Sec-2", "en"), ("", "pga"), ("Sec-1", "en"), ("", "en")]
    assert own_language_first(sections, "en") == [3, 1, 2, 0, 4]
