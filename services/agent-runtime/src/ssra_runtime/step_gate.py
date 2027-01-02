"""The check of each tool call at the gateway: does it belong to a plan, may its skill make it, and has the
turn and the person a call left?

The runtime checks the same before it calls (`nodes/planner.py`). The gateway does not take its word for
it, and it counts for all processes together (ADR-062, ADR-067).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Literal, NamedTuple

from ssra_core import AuthLevel, McpErrorCode, RiskTier, SSRAError, metrics
from ssra_core.deployment import is_reference_mode
from ssra_core.observability import record_security_event
from ssra_security import GrantFault, GrantRefusedError, SharedState, StepGrant

from ssra_runtime.personal_totals import PersonalTotals
from ssra_runtime.plan import OverTotalError
from ssra_runtime.schemas import TurnBudget
from ssra_runtime.skill_policy import (
    SKILL_POLICY,
    SkillFacts,
    no_skill_uses,
    refused_by_skill,
)
from ssra_runtime.step_policy import StepDecision, StepFacts, decide_step, refusal_of
from ssra_runtime.tools.gateway_link import step_grants

_log = logging.getLogger("ssra.step_gate")
_NAMESPACE = "step"
# Longer than any grant is good for, so that no count ends while its plan still runs.
_KEPT_SECONDS = 120
# After the store gave no answer, public reads do not wait for it again for this long.
_STORE_PAUSE_SECONDS = 5.0
_REASONS = (
    *(fault.value for fault in GrantFault),
    "over_limit",
    "over_total",
    "outside_skill",
    "closed_tool",
)


class _Counted(NamedTuple):
    """What the counters say about a call. Before they are asked, nothing speaks against it."""

    has_calls: bool = True
    is_over_total: bool = False
    calls_before: int = 0
    """The calls that the step had made before this one."""
    reason: str = "none"


class _Verdict(NamedTuple):
    decision: StepDecision
    reason: str
    refusal: SSRAError | None = None
    """The error that the caller gets, if the call may not pass."""
    checks: str = "-"
    """The checks of the skill policy that do not hold."""


def step_grants_mode() -> Literal["observe", "enforce"]:
    """Outside reference mode, a call without a good grant never reaches a tool."""
    is_observing = os.environ.get("SSRA_STEP_GRANTS", "observe").strip().lower() == "observe"
    return "observe" if is_observing and is_reference_mode() else "enforce"


def may_use(tool: str, tier: RiskTier, auth_level: AuthLevel) -> bool:
    """Tell whether a caller of this level can get an answer from the tool, if all else is in order."""
    facts = StepFacts(
        tier=tier,
        auth_level=auth_level,
        subject_ref="somebody",
        is_registered=True,
        is_planned=True,
        has_budget=True,
        is_approved=True,
        rate_limited=False,
    )
    return (
        SKILL_POLICY.is_open(tool)
        and SKILL_POLICY.serves(tool, auth_level)
        and decide_step(facts) == "ALLOW"
    )


class StepGate:
    def __init__(self, state: SharedState) -> None:
        self._state = state
        self._totals = PersonalTotals(state)
        # One public read at a time asks the store, so the others do not each wait for a silent one.
        self._asking = threading.Lock()
        self._store_rests_until = 0.0
        if step_grants() is None and step_grants_mode() == "observe":
            _log.warning("step_grants_not_checked: there is no SSRA_GATEWAY_INTERNAL_TOKEN")
        # A series that began at 1 would hide the first refusal from `increase()` in the alert.
        for reason in _REASONS:
            metrics.inc("step_decisions_total", 0.0, labels={"decision": "DENY", "reason": reason})

    def admit(
        self,
        signed: object,
        *,
        tool: str,
        tier: RiskTier,
        is_read: bool,
        arguments: dict[str, Any],
        auth_level: AuthLevel,
        subject_ref: str | None,
        conversation_id: str | None,
        is_approved: bool,
    ) -> None:
        """Let the call pass, or raise the error that the caller gets."""
        if not SKILL_POLICY.is_open(tool):
            # No skill uses it, whoever asks. So this also holds while the gateway only observes.
            self._note(_Verdict("DENY", "closed_tool"), tool)
            record_security_event("step_refused", reason="closed_tool")
            raise no_skill_uses(tool)
        grants = step_grants()
        if grants is None:
            if step_grants_mode() == "observe":
                return  # Without a token of the service, nobody can sign here.
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE, "No key for step grants", status_code=503
            )
        grant: StepGrant | None = None
        fault = "none"
        try:
            grant = grants.check(
                signed, tool=tool, tier=tier, arguments=arguments, subject_ref=subject_ref
            )
        except GrantRefusedError as refused:
            fault = refused.fault.value

        def judge(counted: _Counted) -> _Verdict:
            facts = StepFacts(
                tier=tier,
                auth_level=auth_level,
                subject_ref=subject_ref,
                is_registered=True,  # `GovernedMcpGatewayClient` does not start with another tier.
                is_planned=grant is not None,
                has_budget=counted.has_calls,
                is_approved=is_approved,
                rate_limited=counted.is_over_total,
            )
            decision = decide_step(facts)
            if grant is None or decision != "ALLOW":
                refusal = OverTotalError() if counted.is_over_total else refusal_of(decision, facts)
                return _Verdict(decision, fault if grant is None else counted.reason, refusal)
            refusals = SKILL_POLICY.refusals(
                SkillFacts(
                    intent=grant.intent.value,
                    tool=tool,
                    auth_level=auth_level,
                    calls_before=counted.calls_before,
                    argument_names=tuple(arguments),  # Of the call itself, and not of the grant.
                    arguments=grant.arguments,
                )
            )
            if refusals:
                checks = ",".join(sorted(refusals))
                return _Verdict("DENY", "outside_skill", refused_by_skill(refusals), checks)
            return _Verdict("ALLOW", counted.reason)

        # Only a call that may pass is counted. So both policies decide before the plan is counted, and
        # again before the person is: a refused call takes nothing from the total (ADR-067).
        verdict = judge(_Counted())
        if grant is not None and verdict.refusal is None:
            counted = self._count(grant) if tier != RiskTier.T0 else self._count_public(grant)
            verdict = judge(counted)
            if (
                verdict.refusal is None
                and tier != RiskTier.T0
                and subject_ref is not None
                and not self._totals.take(
                    is_read=is_read,
                    subject_ref=subject_ref,
                    conversation_id=conversation_id,
                    card=None if is_read else arguments.get("confirmation_token"),
                )
            ):
                verdict = judge(counted._replace(is_over_total=True, reason="over_total"))
        self._note(verdict, tool)
        if verdict.refusal is not None and step_grants_mode() == "enforce":
            record_security_event("step_refused", reason=verdict.reason)
            raise verdict.refusal

    @staticmethod
    def _note(verdict: _Verdict, tool: str) -> None:
        labels = {"decision": verdict.decision, "reason": verdict.reason}
        metrics.inc("step_decisions_total", labels=labels)
        if verdict.decision != "ALLOW":
            _log.warning(
                "step_not_allowed mode=%s tool=%s decision=%s reason=%s checks=%s",
                step_grants_mode(),
                tool,
                verdict.decision,
                verdict.reason,
                verdict.checks,
            )

    def _count_public(self, grant: StepGrant) -> _Counted:
        """Count a public read. Without the store it goes on, as in ADR-055."""
        uncounted = _Counted(reason="not_counted")
        with self._asking:
            if time.monotonic() < self._store_rests_until:
                return uncounted
            try:
                return self._count(grant)
            except SSRAError:
                self._store_rests_until = time.monotonic() + _STORE_PAUSE_SECONDS
                return uncounted

    def _count(self, grant: StepGrant) -> _Counted:
        """Count the call for its grant, its plan and its step."""

        def count(key: str) -> int:
            return self._state.add_until_quiet(_NAMESPACE, key, 1, _KEPT_SECONDS)

        # Nobody sends a grant twice: the gateway itself tries a read again.
        if (
            count(f"grant:{grant.grant_id}") > 1
            or count(f"plan:{grant.plan_digest}") > TurnBudget().max_tool_calls
        ):
            return _Counted(has_calls=False, reason="over_limit")
        return _Counted(calls_before=count(f"calls:{grant.plan_digest}:{grant.step_id}") - 1)
