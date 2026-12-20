"""Reference offline stratified human-audit sampler & online evaluation drift detector (`FLOW-G11` / `OQ-013`).

Operates strictly on supplied offline/reference turn metadata until SSRA provisions the
production analytics warehouse (`OQ-013`). Never fabricates live telemetry or stores PII.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

NonBlankShortStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
NonBlankCodeStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=2, max_length=32)
]


class AuditSampleCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: NonBlankShortStr
    locale: NonBlankCodeStr
    tier: Literal["T0", "T1", "T2", "T3", "T4"]
    channel: NonBlankCodeStr
    abstained: bool
    faithfulness_score: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    guard_triggered: bool = False


class AuditSampleBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    seed: str
    sample_rate: float
    total_candidates: int
    sampled_count: int
    priority_included_count: int
    strata_covered: tuple[str, ...]
    selected_turn_ids: tuple[str, ...]
    is_reference_offline_mode: Literal[True] = True
    open_question: Literal["OQ-013"] = "OQ-013"


class WindowEvalMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    window_label: NonBlankShortStr
    sample_count: int = Field(ge=1)
    mean_faithfulness: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    abstention_rate: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    guard_trigger_rate: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)


class OnlineDriftAlert(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: Literal["mean_faithfulness", "abstention_rate", "guard_trigger_rate"]
    baseline_value: float
    current_value: float
    delta: float
    threshold: float
    severity: Literal["WARN", "CRITICAL"]
    summary: str


class OnlineDriftReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    baseline_label: str
    current_label: str
    drift_detected: bool
    alerts: tuple[OnlineDriftAlert, ...]
    is_reference_offline_mode: Literal[True] = True
    open_question: Literal["OQ-013"] = "OQ-013"


def sample_turns_for_human_audit(
    candidates: Sequence[AuditSampleCandidate],
    *,
    sample_rate: float = 0.10,
    seed: str = "2026-12",
    low_faithfulness_threshold: float = 0.80,
) -> AuditSampleBatch:
    """Deterministically sample 5-10%+ of turns stratified by `(locale, tier)` with priority for guard/low-faithfulness anomalies."""
    if not math.isfinite(sample_rate) or not (0.0 < sample_rate <= 1.0):
        raise ValueError("sample_rate must be finite and within (0.0, 1.0]")
    if not math.isfinite(low_faithfulness_threshold) or not (
        0.0 <= low_faithfulness_threshold <= 1.0
    ):
        raise ValueError("low_faithfulness_threshold must be finite and within [0.0, 1.0]")
    if not seed.strip():
        raise ValueError("seed must be non-empty")

    seen_ids: set[str] = set()
    for cand in candidates:
        if cand.turn_id in seen_ids:
            raise ValueError(f"Duplicate turn_id in audit candidates: {cand.turn_id!r}")
        seen_ids.add(cand.turn_id)

    total = len(candidates)
    if total == 0:
        return AuditSampleBatch(
            seed=seed,
            sample_rate=sample_rate,
            total_candidates=0,
            sampled_count=0,
            priority_included_count=0,
            strata_covered=(),
            selected_turn_ids=(),
        )

    target = min(total, max(1, math.ceil(Decimal(total) * Decimal(str(sample_rate)))))
    seed_prefix = f"{len(seed)}:{seed}:"

    priority_by_stratum: dict[str, list[AuditSampleCandidate]] = {}
    normal_by_stratum: dict[str, list[AuditSampleCandidate]] = {}
    for cand in candidates:
        stratum = f"{cand.locale}:{cand.tier}"
        is_priority = cand.guard_triggered or cand.faithfulness_score < low_faithfulness_threshold
        bucket = priority_by_stratum if is_priority else normal_by_stratum
        bucket.setdefault(stratum, []).append(cand)

    for buckets in (priority_by_stratum, normal_by_stratum):
        for items in buckets.values():
            items.sort(
                key=lambda c: hashlib.sha256(f"{seed_prefix}{c.turn_id}".encode()).hexdigest()
            )

    selected: list[AuditSampleCandidate] = []
    selected_per_stratum: Counter[str] = Counter()

    def _drain_round_robin(buckets: dict[str, list[AuditSampleCandidate]]) -> None:
        offsets = dict.fromkeys(buckets, 0)
        while len(selected) < target:
            ordered_keys = sorted(buckets, key=lambda sk: (selected_per_stratum[sk], sk))
            progressed = False
            for skey in ordered_keys:
                if len(selected) >= target:
                    break
                items = buckets[skey]
                idx = offsets[skey]
                if idx < len(items):
                    selected.append(items[idx])
                    offsets[skey] = idx + 1
                    selected_per_stratum[skey] += 1
                    progressed = True
            if not progressed:
                break

    _drain_round_robin(priority_by_stratum)
    priority_included = len(selected)
    _drain_round_robin(normal_by_stratum)

    strata_covered = tuple(sorted(selected_per_stratum))
    return AuditSampleBatch(
        seed=seed,
        sample_rate=sample_rate,
        total_candidates=total,
        sampled_count=len(selected),
        priority_included_count=priority_included,
        strata_covered=strata_covered,
        selected_turn_ids=tuple(c.turn_id for c in selected),
    )


def detect_online_eval_drift(
    baseline: WindowEvalMetrics,
    current: WindowEvalMetrics,
    *,
    max_faithfulness_drop: float = 0.05,
    max_abstention_shift: float = 0.10,
    max_guard_spike: float = 0.03,
    min_window_samples: int = 30,
) -> OnlineDriftReport:
    """Detect faithfulness drop, abstention shift, or guardrail-trigger spike using exact Decimal thresholds."""
    for name, val in (
        ("max_faithfulness_drop", max_faithfulness_drop),
        ("max_abstention_shift", max_abstention_shift),
        ("max_guard_spike", max_guard_spike),
    ):
        if not math.isfinite(val) or not (0.0 < val < 1.0):
            raise ValueError(f"{name} must be finite and strictly within (0.0, 1.0)")
    if min_window_samples < 1:
        raise ValueError("min_window_samples must be >= 1")
    if baseline.sample_count < min_window_samples or current.sample_count < min_window_samples:
        raise ValueError(
            f"Both windows require >= {min_window_samples} samples "
            f"(got baseline={baseline.sample_count}, current={current.sample_count})"
        )

    b_faith = Decimal(str(baseline.mean_faithfulness))
    c_faith = Decimal(str(current.mean_faithfulness))
    b_abs = Decimal(str(baseline.abstention_rate))
    c_abs = Decimal(str(current.abstention_rate))
    b_guard = Decimal(str(baseline.guard_trigger_rate))
    c_guard = Decimal(str(current.guard_trigger_rate))

    checks: tuple[
        tuple[
            Literal["mean_faithfulness", "abstention_rate", "guard_trigger_rate"],
            float,
            float,
            Decimal,
            Decimal,
            float,
            str,
        ],
        ...,
    ] = (
        (
            "mean_faithfulness",
            baseline.mean_faithfulness,
            current.mean_faithfulness,
            c_faith - b_faith,
            b_faith - c_faith,
            max_faithfulness_drop,
            "Mean faithfulness dropped",
        ),
        (
            "abstention_rate",
            baseline.abstention_rate,
            current.abstention_rate,
            c_abs - b_abs,
            abs(c_abs - b_abs),
            max_abstention_shift,
            "Abstention rate shifted",
        ),
        (
            "guard_trigger_rate",
            baseline.guard_trigger_rate,
            current.guard_trigger_rate,
            c_guard - b_guard,
            c_guard - b_guard,
            max_guard_spike,
            "Guardrail trigger rate spiked",
        ),
    )

    alerts: list[OnlineDriftAlert] = []
    for metric, base_val, curr_val, signed_delta, breach_mag, threshold, label in checks:
        thresh_dec = Decimal(str(threshold))
        if breach_mag > thresh_dec:
            severity: Literal["WARN", "CRITICAL"] = (
                "CRITICAL" if breach_mag >= thresh_dec * Decimal("2") else "WARN"
            )
            alerts.append(
                OnlineDriftAlert(
                    metric=metric,
                    baseline_value=base_val,
                    current_value=curr_val,
                    delta=float(signed_delta),
                    threshold=threshold,
                    severity=severity,
                    summary=f"{label} by {signed_delta:+} ({base_val:.4f} -> {curr_val:.4f}).",
                )
            )

    return OnlineDriftReport(
        baseline_label=baseline.window_label,
        current_label=current.window_label,
        drift_detected=bool(alerts),
        alerts=tuple(alerts),
    )
