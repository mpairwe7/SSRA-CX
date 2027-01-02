"""Make the plan of a turn, and let no tool call past it (ADR-060).

Which tool serves which request stands in the tables here. What a tool may do stands in
`ai/policies/risk-tiers.yaml`, and which skill may use it in `ai/policies/capabilities.yaml` (ADR-067).
The workflow cursor lets a person ask something in the middle of a guide and go on with their step.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field
from ssra_core import AuthLevel, Intent, IntentName, RiskTier, SSRAError, new_id
from ssra_security import PlannedCall

from ssra_runtime.arguments import Argument, sources_of, values_of
from ssra_runtime.plan import (
    MAX_GOALS,
    Goal,
    HandoffStep,
    Plan,
    Refusal,
    Request,
    Step,
    StepOutcome,
    ToolStep,
    UnplannedCallError,
    outcome_of,
)
from ssra_runtime.schemas import ToolArtifact
from ssra_runtime.skill_policy import (
    ROOT,
    SKILL_POLICY,
    TIERS_FILE,
    SkillFacts,
    policy_version,
    read_policy,
    refused_by_skill,
)
from ssra_runtime.state import ConversationGraphState
from ssra_runtime.step_policy import StepFacts, decide_step, refusal_of
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_runtime.tools.mcp_client import changes_something

MAX_WORKFLOW_STACK_DEPTH: int = 2
# A message that may not be this long (SMS, USSD) holds one answer.
ROOM_FOR_SEVERAL: int = 600


class ActiveWorkflowCursor(BaseModel):
    """Serializable cursor tracking a taxpayer's position in a multi-step guided journey."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_id: str
    journey_intent: IntentName
    current_step: int = Field(ge=1, default=1)
    total_steps: int = Field(ge=1, default=2)
    status: Literal["ACTIVE", "PAUSED_FOR_DELEGATION", "COMPLETED"] = "ACTIVE"
    officer_note: str = ""


class _Policy(NamedTuple):
    version: str
    intent_tiers: dict[str, RiskTier]
    tool_tiers: dict[str, RiskTier]
    confirmed_tiers: frozenset[RiskTier]
    """A tool of one of these tiers changes something, so a person confirms it first."""


def _load_policy() -> _Policy:
    raw = read_policy((ROOT / TIERS_FILE).read_text(encoding="utf-8"))
    return _Policy(
        version=policy_version(),
        intent_tiers={name: RiskTier(tier) for name, tier in raw["intent_tiers"].items()},
        tool_tiers={name: RiskTier(tier) for name, tier in raw["tool_tiers"].items()},
        confirmed_tiers=frozenset(
            RiskTier(name) for name, tier in raw["tiers"].items() if tier["requires_confirmation"]
        ),
    )


_POLICY = _load_policy()


# --- Which tool serves a request --------------------------------------------------------------------
_TOOLS: Mapping[IntentName, str] = {
    IntentName.KNOWLEDGE_QA: "knowledge.search_knowledge",
    IntentName.GUIDED_TIN_REGISTRATION: "knowledge.search_knowledge",
    IntentName.GUIDED_FILING_AND_PAYMENT: "knowledge.search_knowledge",
    IntentName.GUIDED_TCC: "knowledge.search_knowledge",
    IntentName.CALCULATE_PAYE: "tax-facts.calculate_paye_estimate",
    IntentName.CALCULATE_WITHHOLDING: "tax-facts.calculate_withholding_estimate",
    IntentName.VERIFY_OFFICIAL_CHANNEL: "official-channels.verify_payment_account",
    IntentName.REPORT_SCAM: "official-channels.report_scam",
    IntentName.GET_BALANCE: "ledger.get_balance",
    IntentName.GET_FILING_STATUS: "ledger.get_filing_status",
    IntentName.GET_TCC_STATUS: "tcc.get_tcc_status",
    IntentName.BOOK_APPOINTMENT: "appointments.book_appointment",
    IntentName.CREATE_CASE: "cases.create_case",
}
_DECLARATION = Request(IntentName.GET_FILING_STATUS, "customs.get_declaration_status")
_RECORDS = frozenset(
    {IntentName.GET_BALANCE, IntentName.GET_FILING_STATUS, IntentName.GET_TCC_STATUS}
)
# What one pass reads or prepares beside a personal record, and the words that ask for it.
_BESIDE_A_RECORD: Mapping[Request, tuple[str, ...]] = {
    Request(IntentName.GET_BALANCE, _TOOLS[IntentName.GET_BALANCE]): (
        "balance",
        "how much do i owe",
        "outstanding",
        "gurush kam",
        "medyun",
    ),
    Request(IntentName.GET_FILING_STATUS, _TOOLS[IntentName.GET_FILING_STATUS]): (
        "filing status",
        "did my return",
        "return status",
        "last filed",
    ),
    _DECLARATION: ("customs declaration", "nimule declaration"),
    Request(IntentName.GET_TCC_STATUS, _TOOLS[IntentName.GET_TCC_STATUS]): (
        "tcc status",
        "check my tcc",
        "compliance certificate status",
    ),
    Request(IntentName.CREATE_CASE, _TOOLS[IntentName.CREATE_CASE]): (
        "open a case",
        "create a case",
        "open a support case",
        "reconciliation case",
    ),
    Request(IntentName.BOOK_APPOINTMENT, _TOOLS[IntentName.BOOK_APPOINTMENT]): (
        "book an appointment",
        "book appointment",
        "schedule appointment",
    ),
}
_FACTS = "tax-facts.list_tax_facts"
# A guide may search twice, two long sections need two readings of facts, and a message may name six
# contacts (`channel_candidates.py`).
_MAX_CALLS: Mapping[str, int] = {
    "knowledge.search_knowledge": 2,
    _FACTS: 2,
    "official-channels.verify_payment_account": 6,
    "official-channels.verify_sender": 6,
}


def _customs_request(slots: Mapping[str, Any]) -> Request:
    tool = "customs.estimate_duties" if slots.get("cif_value_usd") else "customs.lookup_tariff"
    return Request(IntentName.KNOWLEDGE_QA, tool)


def _requests(intent: Intent, words: str) -> tuple[Request, ...]:
    """Return everything that one pass answers together, for the first intent and the words."""
    name, slots = intent.intent, intent.slots
    first = Request(name, _TOOLS.get(name))
    if name in _RECORDS:
        lower = words.lower()
        asked = {
            request for request, cues in _BESIDE_A_RECORD.items() if any(c in lower for c in cues)
        }
        if name == IntentName.GET_FILING_STATUS and slots.get("include_customs_declaration"):
            # No intent exists for a declaration, so the classifier files it under this one.
            first = _DECLARATION
        return tuple(r for r in _BESIDE_A_RECORD if r in asked or r == first)
    if name == IntentName.VERIFY_OFFICIAL_CHANNEL and slots.get("verification_mode") == "sender":
        return (Request(name, "official-channels.verify_sender"),)
    if name == IntentName.KNOWLEDGE_QA and slots.get("hs_code"):
        return (_customs_request(slots),)
    beside: list[Request] = []
    if name == IntentName.CALCULATE_PAYE and slots.get("compound_wht"):
        withholding = IntentName.CALCULATE_WITHHOLDING
        beside.append(Request(withholding, _TOOLS[withholding]))
    if name in {IntentName.CALCULATE_PAYE, IntentName.CALCULATE_WITHHOLDING} and slots.get(
        "hs_code"
    ):
        beside.append(_customs_request(slots))
    return (first, *beside)


# --- The plan ---------------------------------------------------------------------------------------
@dataclass(frozen=True)
class PartDraft:
    """What one pass of the turn answers together, before the limits of the whole turn apply."""

    intent: Intent
    tier: RiskTier
    steps: tuple[Request, ...]


def build_execution_plan(*, intent: Intent, canonical_query: str, tier: RiskTier) -> PartDraft:
    """Say what one pass answers for this intent and these words."""
    return PartDraft(intent, tier, _requests(intent, canonical_query))


class TurnPlan(NamedTuple):
    plan: Plan
    goals_of_parts: tuple[tuple[str, ...], ...]
    """The goals that the pass of each part serves. Without one, the part does not run."""
    requests: dict[str, Request]


def build_turn_plan(
    parts: Sequence[PartDraft], *, holds_one_answer: bool = False, is_cut: bool = False
) -> TurnPlan:
    """Put the parts into one plan. Every request gets a step, or a refusal that the answer says.

    *is_cut* says that the message asks for something that is in none of the parts.
    """
    asked = [(part, request) for part, draft in enumerate(parts) for request in draft.steps]
    # Beyond the limit, a request for a person is the last thing to lose.
    people = [item for item in asked[MAX_GOALS:] if item[1].intent == IntentName.HUMAN_HANDOFF]
    kept = [*asked[: MAX_GOALS - len(people)], *people]
    needs_officer = any(r.intent == IntentName.REQUEST_WAIVER_OR_DISPUTE_T4 for _, r in kept)
    goals: list[Goal] = []
    steps: list[Step] = []
    refused: dict[str, Refusal] = {}
    served: list[list[str]] = [[] for _ in parts]
    for part, request in kept:
        goal_id = f"g{len(goals) + 1}"
        goals.append(
            Goal(
                goal_id=goal_id,
                intent=request.intent,
                tier=_POLICY.intent_tiers[request.intent.value],
            )
        )
        is_first = part == 0
        has_write = any(step.kind == "tool" and step.effect == "write" for step in steps)
        refusal = _refusal(
            request,
            needs_officer=needs_officer,
            has_room=is_first or not holds_one_answer or (needs_officer and _is_a_warning(request)),
            has_write=has_write,
        )
        if refusal is not None:
            refused[goal_id] = refusal
            continue
        # One officer serves every request of a turn that only an officer may decide.
        is_for_the_officer = needs_officer and not _is_a_warning(request)
        served[0 if is_for_the_officer else part].append(goal_id)
        steps.extend(_steps(request, goal_id, first_number=len(steps) + 1))
    if not any(served):
        served[0].append(goals[0].goal_id)
    plan = Plan(
        plan_id=new_id("pln"),
        policy_version=_POLICY.version,
        goals=tuple(goals),
        steps=tuple(steps),
        refused=refused,
        is_cut=is_cut or len(kept) < len(asked),
    )
    return TurnPlan(
        plan,
        tuple(map(tuple, served)),
        {goal.goal_id: request for goal, (_, request) in zip(goals, kept, strict=True)},
    )


def _refusal(
    request: Request, *, needs_officer: bool, has_room: bool, has_write: bool
) -> Refusal | None:
    if request.intent == IntentName.OUT_OF_SCOPE:
        return Refusal.OUT_OF_SCOPE
    if needs_officer and not _is_a_warning(request):
        return Refusal.OFFICER_FIRST if request.tool else None
    if not has_room:
        return Refusal.ONE_ANSWER_ONLY
    return Refusal.ONE_WRITE_ONLY if has_write and _changes_something(request.tool) else None


def _is_a_warning(request: Request) -> bool:
    """Tell whether the answer can warn of a fraud. No officer has to decide before that."""
    return request.intent == IntentName.VERIFY_OFFICIAL_CHANNEL


def _changes_something(tool: str | None) -> bool:
    return tool is not None and _POLICY.tool_tiers[tool] in _POLICY.confirmed_tiers


def _steps(request: Request, goal_id: str, *, first_number: int) -> list[Step]:
    if request.tool is None:
        needs_decision = request.intent == IntentName.REQUEST_WAIVER_OR_DISPUTE_T4
        return [
            HandoffStep(
                step_id=f"s{first_number}",
                goal_id=goal_id,
                reason="T4_POLICY" if needs_decision else "USER_REQUEST",
            )
        ]
    tools = [request.tool]
    if request.tool == _TOOLS[IntentName.KNOWLEDGE_QA]:
        tools.append(_FACTS)
    return [
        ToolStep(
            step_id=f"s{number}",
            goal_id=goal_id,
            tool=tool,
            tier=_POLICY.tool_tiers[tool],
            effect="write" if _changes_something(tool) else "read",
            max_calls=_MAX_CALLS.get(tool, 1),
            is_optional=tool == _FACTS,
        )
        for number, tool in enumerate(tools, first_number)
    ]


# --- The calls --------------------------------------------------------------------------------------
def call_planned_tool(
    state: ConversationGraphState,
    gateway: GovernedMcpGatewayClient,
    tool: str,
    arguments: Mapping[str, Argument],
    *,
    step_up_verified_at: datetime | None = None,
    conversation_id: str | None = None,
) -> ToolArtifact:
    """Call a tool that the plan names for this part, and record how the step ended.

    `plan_step.rego` and `capability.rego` both have to allow the call.
    """
    run = state.get("plan_run")
    if run is None:
        raise UnplannedCallError(f"{tool} was called without a plan")
    step = run.claim_call(state.get("goal_ids", ()), tool)
    budget = state.get("budget")
    server_name, tool_name = tool.split(".", 1)
    definition = gateway.servers[server_name].tools[tool_name]
    effect = "write" if changes_something(definition) else "read"
    values, sources = values_of(arguments), sources_of(arguments)
    intent = run.plan.intent_of(step.goal_id)
    facts = StepFacts(
        tier=step.tier,
        auth_level=state.get("auth_level", AuthLevel.ANONYMOUS),
        subject_ref=state.get("subject_ref"),
        is_registered=(definition.tier, effect) == (step.tier, step.effect),
        is_planned=True,  # `claim_call` has raised otherwise.
        has_budget=budget is None or budget.has_room,
        is_approved=gateway.is_confirmed(tool_name, values, conversation_id),
        rate_limited=state.get("is_limited", False),
    )
    refusals = SKILL_POLICY.refusals(
        SkillFacts(
            intent=intent.value,
            tool=tool,
            auth_level=facts.auth_level,
            calls_before=run.calls(step.step_id) - 1,  # `claim_call` has counted this one.
            argument_names=tuple(values),
            arguments=sources,
        )
    )
    try:
        decision = decide_step(facts)
        if decision != "ALLOW":
            if decision == "DENY" and budget is not None:
                budget.refuse_if_late(tool)
            raise refusal_of(decision, facts)
        if refusals:
            raise refused_by_skill(refusals)
        artifact = gateway.invoke_tool(
            server_name=server_name,
            tool_name=tool_name,
            arguments=values,
            auth_level=state.get("auth_level", AuthLevel.ANONYMOUS),
            subject_ref=state.get("subject_ref"),
            step_up_verified_at=step_up_verified_at,
            conversation_id=conversation_id,
            budget=budget,
            call=PlannedCall(run.plan.digest, step.step_id, intent, sources),
        )
    except SSRAError as error:
        run.finish(step, outcome_of(error))
        raise
    run.finish(step, StepOutcome.DONE, artifact.id)
    if budget is not None:
        budget.let_the_part_finish()
    return artifact


def planned_steps(state: ConversationGraphState) -> list[ToolStep]:
    """Return the tool steps of this part."""
    run = state.get("plan_run")
    goal_ids = state.get("goal_ids", ())
    steps = run.plan.steps if run is not None else ()
    return [step for step in steps if step.kind == "tool" and step.goal_id in goal_ids]


def call_planned_tools(
    state: ConversationGraphState,
    gateway: GovernedMcpGatewayClient,
    calls: Mapping[str, Mapping[str, Argument]],
) -> list[ToolArtifact]:
    """Make each call, and raise the first error only when no call worked.

    After a refusal no other call follows, so that one message counts as one refusal (`caller_watch.py`).
    """
    artifacts: list[ToolArtifact] = []
    first_error: SSRAError | None = None
    for tool, arguments in calls.items():
        try:
            artifacts.append(call_planned_tool(state, gateway, tool, arguments))
        except SSRAError as error:
            first_error = first_error or error
            if outcome_of(error) is StepOutcome.NOT_ALLOWED:
                _refuse_reads(state)
                break
    if first_error is not None and not artifacts:
        raise first_error
    return artifacts


def _refuse_reads(state: ConversationGraphState) -> None:
    """Record that the reads of this part that have not run may not run."""
    run = state.get("plan_run")
    for step in planned_steps(state):
        if run is not None and step.effect == "read":
            run.finish_goal(step.goal_id, StepOutcome.NOT_ALLOWED)
