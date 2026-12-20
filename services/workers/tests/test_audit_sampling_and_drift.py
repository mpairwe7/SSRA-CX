"""Tests for reference stratified audit sampling & online drift detection (`FLOW-G11` / `OQ-013`)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from ssra_workers import (
    AuditSampleCandidate,
    WindowEvalMetrics,
    detect_online_eval_drift,
    sample_turns_for_human_audit,
)


def _make_candidates() -> list[AuditSampleCandidate]:
    rows: list[AuditSampleCandidate] = []
    idx = 0
    for locale in ("en", "ar", "pga", "din"):
        for tier in ("T0", "T1", "T4"):
            for j in range(5):
                idx += 1
                rows.append(
                    AuditSampleCandidate(
                        turn_id=f"turn_{idx:03d}",
                        locale=locale,
                        tier=tier,
                        channel="web" if j % 2 == 0 else "voice",
                        abstained=(tier == "T4"),
                        faithfulness_score=0.40 if idx in (7, 29) else 0.98,
                        guard_triggered=(idx == 14),
                    )
                )
    return rows


def test_stratified_human_audit_sampler_is_deterministic_exact_and_covers_all_strata() -> None:
    candidates = _make_candidates()
    batch_a = sample_turns_for_human_audit(candidates, sample_rate=0.10, seed="2026-12-w51")
    batch_b = sample_turns_for_human_audit(
        list(reversed(candidates)), sample_rate=0.10, seed="2026-12-w51"
    )
    assert batch_a == batch_b
    assert batch_a.is_reference_offline_mode is True
    assert batch_a.open_question == "OQ-013"
    assert batch_a.total_candidates == 60
    assert batch_a.sampled_count == 6
    assert batch_a.priority_included_count == 3
    assert {"turn_007", "turn_014", "turn_029"}.issubset(set(batch_a.selected_turn_ids))
    assert len(batch_a.strata_covered) >= 4

    cands_100 = [
        AuditSampleCandidate(
            turn_id=f"t_{i:03d}",
            locale="en",
            tier="T0",
            channel="web",
            abstained=False,
            faithfulness_score=0.99,
        )
        for i in range(100)
    ]
    assert sample_turns_for_human_audit(cands_100, sample_rate=0.07, seed="s1").sampled_count == 7

    cands_4 = [
        AuditSampleCandidate(
            turn_id=f"{loc}_{j}",
            locale=loc,
            tier="T0",
            channel="web",
            abstained=False,
            faithfulness_score=0.99,
            guard_triggered=(loc == "ar" and j == 0),
        )
        for loc in ("ar", "din", "en", "pga")
        for j in range(2)
    ]
    batch_4 = sample_turns_for_human_audit(cands_4, sample_rate=0.5, seed="s1")
    assert batch_4.strata_covered == ("ar:T0", "din:T0", "en:T0", "pga:T0")

    empty = sample_turns_for_human_audit([], sample_rate=0.05, seed="2026-12")
    assert empty.sampled_count == 0
    assert empty.selected_turn_ids == ()

    with pytest.raises(ValueError, match="Duplicate turn_id"):
        sample_turns_for_human_audit([candidates[0], candidates[0]])
    with pytest.raises(ValueError, match="sample_rate"):
        sample_turns_for_human_audit(candidates, sample_rate=0.0)
    with pytest.raises(ValueError, match="sample_rate"):
        sample_turns_for_human_audit(candidates, sample_rate=1.5)
    with pytest.raises(ValueError, match="low_faithfulness_threshold"):
        sample_turns_for_human_audit(candidates, low_faithfulness_threshold=-0.1)
    with pytest.raises(ValueError, match="seed"):
        sample_turns_for_human_audit(candidates, seed="   ")
    with pytest.raises(ValidationError):
        AuditSampleCandidate(
            turn_id="   ",
            locale="en",
            tier="T0",
            channel="web",
            abstained=False,
            faithfulness_score=0.9,
        )
    with pytest.raises(ValidationError):
        AuditSampleCandidate(
            turn_id="bad_nan",
            locale="en",
            tier="T0",
            channel="web",
            abstained=False,
            faithfulness_score=float("nan"),
        )


def test_online_eval_drift_detector_uses_exact_decimal_boundaries() -> None:
    baseline = WindowEvalMetrics(
        window_label="2026-W50",
        sample_count=120,
        mean_faithfulness=0.98,
        abstention_rate=0.15,
        guard_trigger_rate=0.01,
    )
    stable = WindowEvalMetrics(
        window_label="2026-W51",
        sample_count=120,
        mean_faithfulness=0.96,
        abstention_rate=0.18,
        guard_trigger_rate=0.02,
    )
    ok_report = detect_online_eval_drift(baseline, stable)
    assert ok_report.drift_detected is False
    assert ok_report.alerts == ()
    assert ok_report.is_reference_offline_mode is True
    assert ok_report.open_question == "OQ-013"

    exact_base = WindowEvalMetrics(
        window_label="exact-b",
        sample_count=50,
        mean_faithfulness=0.90,
        abstention_rate=0.30,
        guard_trigger_rate=0.25,
    )
    exact_curr = WindowEvalMetrics(
        window_label="exact-c",
        sample_count=50,
        mean_faithfulness=0.85,
        abstention_rate=0.40,
        guard_trigger_rate=0.28,
    )
    assert detect_online_eval_drift(exact_base, exact_curr).drift_detected is False

    subtle_drop = WindowEvalMetrics(
        window_label="2026-W51-subtle",
        sample_count=120,
        mean_faithfulness=0.92996,
        abstention_rate=0.15,
        guard_trigger_rate=0.01,
    )
    subtle_report = detect_online_eval_drift(baseline, subtle_drop)
    assert subtle_report.drift_detected is True
    assert len(subtle_report.alerts) == 1
    assert subtle_report.alerts[0].metric == "mean_faithfulness"
    assert subtle_report.alerts[0].severity == "WARN"
    assert abs(subtle_report.alerts[0].delta) > subtle_report.alerts[0].threshold

    exact_2x = WindowEvalMetrics(
        window_label="2026-W52-2x",
        sample_count=100,
        mean_faithfulness=0.88,
        abstention_rate=0.35,
        guard_trigger_rate=0.07,
    )
    incident = detect_online_eval_drift(baseline, exact_2x)
    assert incident.drift_detected is True
    assert {a.metric for a in incident.alerts} == {
        "mean_faithfulness",
        "abstention_rate",
        "guard_trigger_rate",
    }
    assert all(a.severity == "CRITICAL" for a in incident.alerts)

    tiny = WindowEvalMetrics(
        window_label="2026-W52-tiny",
        sample_count=5,
        mean_faithfulness=0.50,
        abstention_rate=0.50,
        guard_trigger_rate=0.20,
    )
    with pytest.raises(ValueError, match="require >= 30 samples"):
        detect_online_eval_drift(baseline, tiny)
    with pytest.raises(ValueError, match="max_faithfulness_drop"):
        detect_online_eval_drift(baseline, stable, max_faithfulness_drop=0.0)
    with pytest.raises(ValueError, match="max_abstention_shift"):
        detect_online_eval_drift(baseline, stable, max_abstention_shift=1.0)
    with pytest.raises(ValueError, match="min_window_samples"):
        detect_online_eval_drift(baseline, stable, min_window_samples=0)
    with pytest.raises(ValidationError):
        WindowEvalMetrics(
            window_label="nan",
            sample_count=30,
            mean_faithfulness=float("nan"),
            abstention_rate=0.1,
            guard_trigger_rate=0.0,
        )
