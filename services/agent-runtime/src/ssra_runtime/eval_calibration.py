"""Calibrated evaluation judge agreement & bias-symmetry verifier (`EVAL-G08`).

Enforces December 2026 chance-corrected inter-rater agreement (Cohen's kappa >= 0.75)
and pairwise position-flip consistency (>= 0.95) before any automated judge may gate CI.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

_VALID_PAIRWISE_WINNERS = frozenset({"A", "B", "TIE"})
_FLIPPED_WINNER = {"A": "B", "B": "A", "TIE": "TIE"}


@dataclass(frozen=True)
class JudgeCalibrationResult:
    sample_count: int
    raw_agreement: float
    cohens_kappa: float
    position_flip_consistency: float | None
    meets_kappa_gate: bool
    meets_position_gate: bool
    gate_approved: bool


def _cohens_kappa_raw(rater_a: Sequence[str], rater_b: Sequence[str]) -> float:
    n = len(rater_a)
    if n == 0 or n != len(rater_b):
        raise ValueError("rater_a and rater_b must be non-empty sequences of equal length")
    agreed = sum(1 for a, b in zip(rater_a, rater_b, strict=True) if a == b)
    p_o = agreed / n
    counts_a = Counter(rater_a)
    counts_b = Counter(rater_b)
    labels = set(counts_a) | set(counts_b)
    p_e = sum((counts_a[lbl] / n) * (counts_b[lbl] / n) for lbl in labels)
    denom = 1.0 - p_e
    if abs(denom) <= 1e-12:
        return 0.0
    return (p_o - p_e) / denom


def cohens_kappa(rater_a: Sequence[str], rater_b: Sequence[str]) -> float:
    """Compute chance-corrected Cohen's kappa between two categorical rater label sequences; returns 0.0 on degenerate single-class constant raters."""
    return round(_cohens_kappa_raw(rater_a, rater_b), 4)


def _position_flip_consistency_raw(
    forward_winners: Sequence[str],
    swapped_winners: Sequence[str],
) -> float:
    n = len(forward_winners)
    if n == 0 or n != len(swapped_winners):
        raise ValueError("forward_winners and swapped_winners must be non-empty equal sequences")
    consistent = 0
    for fwd_raw, swp_raw in zip(forward_winners, swapped_winners, strict=True):
        fwd = fwd_raw.strip().upper()
        swp = swp_raw.strip().upper()
        if fwd not in _VALID_PAIRWISE_WINNERS or swp not in _VALID_PAIRWISE_WINNERS:
            raise ValueError(f"Unsupported pairwise winner label: {fwd_raw!r} / {swp_raw!r}")
        if _FLIPPED_WINNER[fwd] == swp:
            consistent += 1
    return consistent / n


def position_flip_consistency(
    forward_winners: Sequence[str],
    swapped_winners: Sequence[str],
) -> float:
    """Measure pairwise judge order-invariance when candidate positions (A, B) are swapped."""
    return round(_position_flip_consistency_raw(forward_winners, swapped_winners), 4)


def evaluate_judge_calibration(
    *,
    human_labels: Sequence[str],
    judge_labels: Sequence[str],
    forward_winners: Sequence[str] | None = None,
    swapped_winners: Sequence[str] | None = None,
    min_samples: int = 150,
    min_kappa: float = 0.75,
    min_position_consistency: float = 0.95,
    min_position_samples: int = 30,
) -> JudgeCalibrationResult:
    """Evaluate whether an automated judge satisfies sample-size, kappa, and order-symmetry gates."""
    raw_kappa = _cohens_kappa_raw(human_labels, judge_labels)
    n = len(human_labels)
    raw_agreement = round(
        sum(1 for a, b in zip(human_labels, judge_labels, strict=True) if a == b) / n, 4
    )
    raw_pos: float | None = None
    pos_count = 0
    if forward_winners is not None or swapped_winners is not None:
        if forward_winners is None or swapped_winners is None:
            raise ValueError("Both forward_winners and swapped_winners must be provided together")
        raw_pos = _position_flip_consistency_raw(forward_winners, swapped_winners)
        pos_count = len(forward_winners)

    meets_kappa = raw_kappa >= min_kappa
    meets_pos = (
        raw_pos is not None
        and pos_count >= min_position_samples
        and raw_pos >= min_position_consistency
    )
    approved = n >= min_samples and meets_kappa and meets_pos
    return JudgeCalibrationResult(
        sample_count=n,
        raw_agreement=raw_agreement,
        cohens_kappa=round(raw_kappa, 4),
        position_flip_consistency=round(raw_pos, 4) if raw_pos is not None else None,
        meets_kappa_gate=meets_kappa,
        meets_position_gate=meets_pos,
        gate_approved=approved,
    )
