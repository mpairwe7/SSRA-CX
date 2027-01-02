"""The plan of a turn: what the person asked for, which steps serve it, and how each one ended (ADR-060).

The plan is fixed before the first tool runs, and nothing that a tool returns can change it. Code that
builds a plan cannot lose a request: a goal without a step and without a refusal is no valid plan.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable
from enum import StrEnum
from typing import Annotated, Literal, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from ssra_core import IntentName, McpErrorCode, RiskTier, SSRAError

MAX_GOALS = 6
MAX_STEPS = 12


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StepOutcome(StrEnum):
    DONE = "done"
    HANDED_OVER = "handed_over"
    NOT_NEEDED = "not_needed"
    AWAITS_PERSON = "awaits_person"
    NO_EVIDENCE = "no_evidence"
    OVER_BUDGET = "over_budget"
    OVER_TOTAL = "over_total"
    """The person asked for a lot in a short time. A new message does not help before a while."""
    NOT_ALLOWED = "not_allowed"
    FAILED = "failed"
    NOT_RUN = "not_run"


class Refusal(StrEnum):
    """Why the plan has no step for a goal. The answer says it."""

    OFFICER_FIRST = "officer_first"
    ONE_WRITE_ONLY = "one_write_only"
    ONE_ANSWER_ONLY = "one_answer_only"
    OUT_OF_SCOPE = "out_of_scope"


class Request(NamedTuple):
    """One thing that a message asks for. Without a tool, an officer serves it, or nobody does."""

    intent: IntentName
    tool: str | None


class Goal(_Contract):
    goal_id: Annotated[str, Field(pattern=r"^g[1-6]$")]
    intent: IntentName
    tier: RiskTier


class ToolStep(_Contract):
    kind: Literal["tool"] = "tool"
    step_id: Annotated[str, Field(pattern=r"^s\d{1,2}$")]
    goal_id: str
    tool: Annotated[str, Field(pattern=r"^[a-z][a-z-]*\.[a-z][a-z0-9_]*$")]
    tier: RiskTier
    effect: Literal["read", "write"] = "read"
    max_calls: Annotated[int, Field(ge=1, le=6)] = 1
    is_optional: bool = False


class HandoffStep(_Contract):
    kind: Literal["handoff"] = "handoff"
    step_id: Annotated[str, Field(pattern=r"^s\d{1,2}$")]
    goal_id: str
    reason: Literal["USER_REQUEST", "T4_POLICY"]


Step = Annotated[ToolStep | HandoffStep, Field(discriminator="kind")]


class Plan(_Contract):
    plan_version: Literal["2.0"] = "2.0"
    plan_id: str
    policy_version: str
    goals: Annotated[tuple[Goal, ...], Field(min_length=1, max_length=MAX_GOALS)]
    steps: Annotated[tuple[Step, ...], Field(max_length=MAX_STEPS)]
    refused: dict[str, Refusal] = Field(default_factory=dict)
    is_cut: bool = False
    """The message asked for more than a plan holds."""

    @model_validator(mode="after")
    def _loses_no_goal(self) -> Self:
        goals = [goal.goal_id for goal in self.goals]
        planned = {step.goal_id for step in self.steps}
        if len(set(goals)) != len(goals) or len({s.step_id for s in self.steps}) != len(self.steps):
            raise ValueError("two goals or two steps have the same id")
        if (planned | self.refused.keys()) - set(goals):
            raise ValueError("a step or a refusal names an unknown goal")
        if planned & self.refused.keys():
            raise ValueError("a refused goal has a step")
        if lost := set(goals) - planned - self.refused.keys():
            raise ValueError(f"goals without a step or a refusal: {sorted(lost)}")
        if sum(step.kind == "tool" and step.effect == "write" for step in self.steps) > 1:
            raise ValueError("a plan holds at most one write")
        return self

    @property
    def digest(self) -> str:
        # Sorted, because a store may give the keys back in another order.
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def intent_of(self, goal_id: str) -> IntentName:
        return next(goal.intent for goal in self.goals if goal.goal_id == goal_id)

    def steps_of(self, goal_id: str) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.goal_id == goal_id)


class GoalState(_Contract):
    goal_id: str
    intent: IntentName
    tier: RiskTier
    open_because: StepOutcome | Refusal | None = None
    """Nothing when the goal was reached."""


class Verdict(_Contract):
    """What was reached. `status` is computed here, and no caller can set it."""

    plan_digest: str
    goals: tuple[GoalState, ...]
    faults: tuple[str, ...] = ()
    is_cut: bool = False
    """The message asked for more than the goals say, so the turn is not complete."""

    @property
    def status(self) -> Literal["complete", "partial", "nothing"]:
        is_open = [goal.open_because is not None for goal in self.goals]
        if all(is_open):
            return "nothing"
        return "partial" if any(is_open) or self.faults or self.is_cut else "complete"

    @property
    def open_goals(self) -> tuple[GoalState, ...]:
        return tuple(goal for goal in self.goals if goal.open_because is not None)


class UnplannedCallError(RuntimeError):
    """The code asked for a tool that the plan does not name for this goal."""


_REACHED = frozenset({StepOutcome.DONE, StepOutcome.HANDED_OVER})


class TurnIsOverError(SSRAError):
    """The time of the turn ended before this call was sent."""

    def __init__(self, tool: str) -> None:
        super().__init__(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            f"The time of this turn is over, so '{tool}' was not called",
            status_code=503,
        )


class OverTotalError(SSRAError):
    """The person, or the conversation, has no personal read or no action left for now (ADR-067)."""

    def __init__(self) -> None:
        super().__init__(
            McpErrorCode.RATE_LIMITED, "This caller has no call left for now", status_code=429
        )


def outcome_of(error: SSRAError) -> StepOutcome:
    if isinstance(error, OverTotalError):
        return StepOutcome.OVER_TOTAL
    if error.code is McpErrorCode.RATE_LIMITED or isinstance(error, TurnIsOverError):
        return StepOutcome.OVER_BUDGET
    if error.code in {McpErrorCode.NOT_AUTHORIZED, McpErrorCode.STEP_UP_REQUIRED}:
        return StepOutcome.NOT_ALLOWED
    if error.code is McpErrorCode.NOT_FOUND:
        return StepOutcome.NO_EVIDENCE
    return StepOutcome.FAILED


class PlanRun:
    """How each step of one plan ended. Only the first end that is no success counts."""

    def __init__(self, plan: Plan) -> None:
        self.plan = plan
        self._outcomes: dict[str, StepOutcome] = {}
        self._artifacts: dict[str, tuple[str, ...]] = {}
        self._calls: dict[str, int] = {}
        self._without_evidence: set[str] = set()
        self._unreliable: set[str] = set()
        self.is_cut = plan.is_cut

    def claim_call(self, goal_ids: Collection[str], tool: str) -> ToolStep:
        """Return the step that allows this call for one of the goals, and count the call."""
        for step in self.plan.steps:
            if step.kind == "tool" and step.tool == tool and step.goal_id in goal_ids:
                calls = self._calls.get(step.step_id, 0)
                if calls >= step.max_calls:
                    raise UnplannedCallError(f"{tool} has no call left in step {step.step_id}")
                self._calls[step.step_id] = calls + 1
                return step
        raise UnplannedCallError(f"the plan has no step {tool} for {sorted(goal_ids)}")

    def finish(
        self, step: ToolStep | HandoffStep, outcome: StepOutcome, artifact_id: str | None = None
    ) -> None:
        if outcome is StepOutcome.DONE and artifact_id is None:
            outcome = StepOutcome.FAILED
        step_id = step.step_id
        if self._outcomes.get(step_id, StepOutcome.DONE) is StepOutcome.DONE:
            self._outcomes[step_id] = outcome
        if artifact_id is not None:
            self._artifacts[step_id] = (*self._artifacts.get(step_id, ()), artifact_id)

    def finish_goal(self, goal_id: str, outcome: StepOutcome) -> None:
        """Give every step of the goal that has not run this outcome."""
        for step in self.plan.steps_of(goal_id):
            if step.step_id not in self._outcomes:
                self.finish(step, outcome)

    def withdraw_the_write(self) -> None:
        """Nobody can agree to the action of this plan, because its card is not in the answer."""
        for step in self.plan.steps:
            is_write = step.kind == "tool" and step.effect == "write"
            if is_write and self._outcomes.get(step.step_id) is StepOutcome.AWAITS_PERSON:
                self._outcomes[step.step_id] = StepOutcome.NOT_RUN

    def found_no_evidence(self, goal_id: str) -> None:
        """The steps ran, and the answer still had to abstain."""
        self._without_evidence.add(goal_id)

    def found_a_fault(self, goal_id: str) -> None:
        """The steps ran, and a check of what they returned failed."""
        self._unreliable.add(goal_id)

    def outcome(self, step: ToolStep | HandoffStep) -> StepOutcome:
        is_optional = step.kind == "tool" and step.is_optional
        unset = StepOutcome.NOT_NEEDED if is_optional else StepOutcome.NOT_RUN
        return self._outcomes.get(step.step_id, unset)

    def calls(self, step_id: str) -> int:
        return self._calls.get(step_id, 0)

    def artifact_ids(self, step_id: str) -> tuple[str, ...]:
        return self._artifacts.get(step_id, ())

    def _open_because(self, goal: Goal) -> StepOutcome | Refusal | None:
        if refusal := self.plan.refused.get(goal.goal_id):
            return refusal
        if goal.goal_id in self._unreliable:
            return StepOutcome.FAILED
        outcomes = [self.outcome(step) for step in self.plan.steps_of(goal.goal_id)]
        for outcome in outcomes:
            if outcome not in _REACHED and outcome is not StepOutcome.NOT_NEEDED:
                return outcome
        if not _REACHED.intersection(outcomes):
            return StepOutcome.NOT_RUN
        return StepOutcome.NO_EVIDENCE if goal.goal_id in self._without_evidence else None

    def verdict(self, faults: Iterable[str] = ()) -> Verdict:
        return Verdict(
            plan_digest=self.plan.digest,
            goals=tuple(
                GoalState(
                    goal_id=goal.goal_id,
                    intent=goal.intent,
                    tier=goal.tier,
                    open_because=self._open_because(goal),
                )
                for goal in self.plan.goals
            ),
            faults=tuple(faults),
            is_cut=self.is_cut,
        )
