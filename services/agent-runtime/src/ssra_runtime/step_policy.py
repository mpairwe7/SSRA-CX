"""Decide on one tool call of a plan, as `ai/policies/plan_step.rego` does (ADR-062).

`tools/verify_opa_policy_parity.py` compares the two for every input.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ssra_core import AuthLevel, McpErrorCode, RiskTier, SSRAError

StepDecision = Literal["ALLOW", "DENY", "STEP_UP", "AWAIT_APPROVAL", "HANDOFF"]

_SIGNED_IN = frozenset({AuthLevel.T1_TIN_BOUND, AuthLevel.T3_STEP_UP, AuthLevel.STAFF_PASSKEY})


@dataclass(frozen=True, kw_only=True)
class StepFacts:
    """What code knows about a call. The inputs of the policy have the same meaning."""

    tier: RiskTier
    auth_level: AuthLevel
    subject_ref: str | None
    is_registered: bool
    is_planned: bool
    has_budget: bool
    is_approved: bool
    rate_limited: bool


def decide_step(facts: StepFacts) -> StepDecision:
    if facts.rate_limited:
        return "DENY"
    if facts.tier == RiskTier.T4:
        return "HANDOFF"
    if not facts.is_registered:
        return "DENY"
    if facts.tier != RiskTier.T0:
        levels = {AuthLevel.T3_STEP_UP} if facts.tier == RiskTier.T3 else _SIGNED_IN
        if facts.auth_level not in levels or facts.subject_ref is None:
            return "STEP_UP"
        if facts.tier != RiskTier.T1 and not facts.is_approved:
            return "AWAIT_APPROVAL"
    return "ALLOW" if facts.is_planned and facts.has_budget else "DENY"


def refusal_of(decision: StepDecision, facts: StepFacts) -> SSRAError:
    """Return the error for a call that the decision does not let pass."""
    if facts.rate_limited:
        return SSRAError(
            McpErrorCode.RATE_LIMITED, "This caller has no call left for now", status_code=429
        )
    if decision == "STEP_UP":
        return SSRAError(
            McpErrorCode.STEP_UP_REQUIRED,
            "This tool needs a taxpayer who is signed in",
            status_code=403,
        )
    if decision == "DENY" and not facts.is_planned:
        # A fault between our own services, such as a wrong clock. The person lacks no right.
        return SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "The call came without a good grant of a plan",
            status_code=503,
        )
    if decision == "DENY" and not facts.has_budget:
        return SSRAError(
            McpErrorCode.RATE_LIMITED, "The turn has no tool call left", status_code=429
        )
    return SSRAError(
        McpErrorCode.NOT_AUTHORIZED, f"The step policy answers {decision}", status_code=403
    )
