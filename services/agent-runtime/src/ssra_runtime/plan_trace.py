"""The record of a plan for the audit log and the replay (ADR-060).

It holds ids, codes and counts only. What a person wrote, what a tool was asked or returned, and whose
records it read stay out.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Iterable, Mapping
from typing import Any

from ssra_runtime.plan import Plan, PlanRun, Verdict
from ssra_runtime.schemas import TurnBudget

_CODE_RE = re.compile(r"[A-Z][A-Z0-9_]*")


def flag_codes(flags: Iterable[str]) -> list[str]:
    """Return the code of each safety flag or fault. After the colon, it can quote the answer."""
    codes = (flag.partition(":")[0] for flag in flags)
    return sorted({code if _CODE_RE.fullmatch(code) else "UNRECOGNISED_FLAG" for code in codes})


def _time_left_ms(deadline: float | None) -> int | None:
    if deadline is None or not math.isfinite(deadline):
        return None
    return max(0, round((deadline - time.monotonic()) * 1000))


def plan_trace(
    run: PlanRun, budget: TurnBudget | None, verdict: Verdict | None = None
) -> dict[str, Any]:
    """Return the plan, how each step ended, and what stayed open, as JSON data.

    Without a verdict, the one of the run counts, which knows no faults.
    """
    verdict = verdict or run.verdict()
    return {
        "plan": run.plan.model_dump(mode="json"),
        "digest": run.plan.digest,
        "steps": [
            {
                "step_id": step.step_id,
                "outcome": run.outcome(step).value,
                "calls": run.calls(step.step_id),
                "artifact_ids": list(run.artifact_ids(step.step_id)),
            }
            for step in run.plan.steps
        ],
        "verdict": {
            "status": verdict.status,
            "open_goals": [goal.model_dump(mode="json") for goal in verdict.open_goals],
            "faults": flag_codes(verdict.faults),
            "is_cut": verdict.is_cut,
        },
        "limits": {
            "max_tool_calls": budget.max_tool_calls,
            "tool_calls_used": budget.tool_calls_used,
            "time_left_ms": _time_left_ms(budget.deadline_monotonic),
        }
        if budget
        else None,
    }


def rebuild_plan(trace: Mapping[str, Any]) -> Plan:
    """Give the plan back, or raise `ValueError` if it is not the one that the digest names."""
    plan = Plan.model_validate(trace.get("plan"))
    if plan.digest != trace.get("digest"):
        raise ValueError("the plan in this trace does not have the digest of the trace")
    return plan
