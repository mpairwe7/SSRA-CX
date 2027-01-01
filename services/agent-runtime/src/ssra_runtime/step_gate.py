"""The check of each tool call at the gateway: does it belong to a plan, and has the turn a call left?

The runtime checks the same before it calls (`nodes/planner.py`). The gateway does not take its word for
it, and it counts for all processes together (ADR-062).
"""

from __future__ import annotations

import logging
import os
from typing import Any, Literal

from ssra_core import AuthLevel, McpErrorCode, RiskTier, SSRAError, metrics
from ssra_core.deployment import is_reference_mode
from ssra_core.observability import record_security_event
from ssra_security import GrantRefusedError, SharedState, StepGrant

from ssra_runtime.schemas import TurnBudget
from ssra_runtime.step_policy import StepFacts, decide_step, refusal_of
from ssra_runtime.tools.gateway_link import step_grants

_log = logging.getLogger("ssra.step_gate")
_NAMESPACE = "step"
# Longer than any grant is good for, so that no count ends while its plan still runs.
_KEPT_SECONDS = 120
# A read that failed is tried once more with the same grant.
_MOST_USES_OF_A_READ = 2


def step_grants_mode() -> Literal["observe", "enforce"]:
    """Outside reference mode, a call without a good grant never reaches a tool."""
    is_observing = os.environ.get("SSRA_STEP_GRANTS", "observe").strip().lower() == "observe"
    return "observe" if is_observing and is_reference_mode() else "enforce"


class StepGate:
    def __init__(self, state: SharedState) -> None:
        self._state = state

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
        is_approved: bool,
    ) -> None:
        """Let the call pass, or raise the error that the caller gets."""
        grants = step_grants()
        if grants is None and is_reference_mode():
            return  # Without a token of the service, nobody can sign here.
        grant: StepGrant | None = None
        has_calls, reason = True, "none"
        try:
            if grants is None:
                raise SSRAError(
                    McpErrorCode.UPSTREAM_UNAVAILABLE, "No key for step grants", status_code=503
                )
            grant = grants.check(
                signed, tool=tool, tier=tier, arguments=arguments, subject_ref=subject_ref
            )
            has_calls = self._has_calls(grant, is_read=is_read)
            reason = "none" if has_calls else "over_limit"
        except GrantRefusedError as refused:
            reason = refused.fault.value
        except SSRAError:
            if grant is None or tier != RiskTier.T0:
                raise
            reason = "not_counted"  # Public reads go on without the store, as in ADR-055.
        facts = StepFacts(
            tier=tier,
            auth_level=auth_level,
            subject_ref=subject_ref,
            is_registered=True,  # `GovernedMcpGatewayClient` does not start with another tier.
            is_planned=grant is not None,
            has_budget=has_calls,
            is_approved=is_approved,
        )
        decision = decide_step(facts)
        metrics.inc("step_decisions_total", labels={"decision": decision, "reason": reason})
        if decision == "ALLOW":
            return
        mode = step_grants_mode()
        _log.warning(
            "step_not_allowed mode=%s tool=%s decision=%s reason=%s", mode, tool, decision, reason
        )
        if mode == "enforce":
            record_security_event("step_refused", reason=reason)
            raise refusal_of(decision, facts)

    def _has_calls(self, grant: StepGrant, *, is_read: bool) -> bool:
        def count(key: str) -> int:
            return self._state.add_until_quiet(_NAMESPACE, key, 1, _KEPT_SECONDS)

        uses = count(f"grant:{grant.grant_id}")
        if uses > (_MOST_USES_OF_A_READ if is_read else 1):
            return False
        most_calls = TurnBudget().max_tool_calls
        return uses > 1 or count(f"plan:{grant.plan_digest}") <= most_calls
