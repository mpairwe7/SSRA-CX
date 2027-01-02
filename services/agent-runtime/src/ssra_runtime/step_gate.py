"""The check of each tool call at the gateway: does it belong to a plan, and has the turn a call left?

The runtime checks the same before it calls (`nodes/planner.py`). The gateway does not take its word for
it, and it counts for all processes together (ADR-062).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Literal

from ssra_core import AuthLevel, McpErrorCode, RiskTier, SSRAError, metrics
from ssra_core.deployment import is_reference_mode
from ssra_core.observability import record_security_event
from ssra_security import GrantFault, GrantRefusedError, SharedState, StepGrant

from ssra_runtime.schemas import TurnBudget
from ssra_runtime.step_policy import StepFacts, decide_step, refusal_of
from ssra_runtime.tools.gateway_link import step_grants

_log = logging.getLogger("ssra.step_gate")
_NAMESPACE = "step"
# Longer than any grant is good for, so that no count ends while its plan still runs.
_KEPT_SECONDS = 120
# A read that failed is tried once more with the same grant.
_MOST_USES_OF_A_READ = 2
# After the store gave no answer, public reads do not wait for it again for this long.
_STORE_PAUSE_SECONDS = 5.0


def step_grants_mode() -> Literal["observe", "enforce"]:
    """Outside reference mode, a call without a good grant never reaches a tool."""
    is_observing = os.environ.get("SSRA_STEP_GRANTS", "observe").strip().lower() == "observe"
    return "observe" if is_observing and is_reference_mode() else "enforce"


class StepGate:
    def __init__(self, state: SharedState) -> None:
        self._state = state
        # One public read at a time asks the store, so the others do not each wait for a silent one.
        self._asking = threading.Lock()
        self._store_rests_until = 0.0
        if step_grants() is None and step_grants_mode() == "observe":
            _log.warning("step_grants_not_checked: there is no SSRA_GATEWAY_INTERNAL_TOKEN")
        # A series that began at 1 would hide the first refusal from `increase()` in the alert.
        for reason in (*(fault.value for fault in GrantFault), "over_limit"):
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
        is_approved: bool,
    ) -> None:
        """Let the call pass, or raise the error that the caller gets."""
        grants = step_grants()
        if grants is None and step_grants_mode() == "observe":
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
            count = self._has_public_calls if tier == RiskTier.T0 else self._has_calls
            has_calls = count(grant, is_read=is_read)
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

    def _has_public_calls(self, grant: StepGrant, *, is_read: bool) -> bool:
        with self._asking:
            if time.monotonic() < self._store_rests_until:
                raise SSRAError(
                    McpErrorCode.UPSTREAM_UNAVAILABLE, "The store does not answer", status_code=503
                )
            try:
                return self._has_calls(grant, is_read=is_read)
            except SSRAError:
                self._store_rests_until = time.monotonic() + _STORE_PAUSE_SECONDS
                raise

    def _has_calls(self, grant: StepGrant, *, is_read: bool) -> bool:
        def count(key: str, amount: int) -> int:
            return self._state.add_until_quiet(_NAMESPACE, key, amount, _KEPT_SECONDS)

        uses = count(f"grant:{grant.grant_id}", 1)
        if uses > (_MOST_USES_OF_A_READ if is_read else 1):
            return False
        admitted = f"admitted:{grant.grant_id}"
        if uses > 1 and count(admitted, 0):
            return True  # A second attempt is no second call.
        # The first attempt was refused, or the store failed before it was counted. So it counts now.
        if count(f"plan:{grant.plan_digest}", 1) > TurnBudget().max_tool_calls:
            return False
        count(admitted, 1)
        return True
