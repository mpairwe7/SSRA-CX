"""Run one pass for each part of a message, and join the answers into one (ADR-060).

What one pass of policy gate, tools, compose and output guard answers together is a part. Each part has
its own intent, words, tier and policy decision. All parts share the plan, the budget and the deadline.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple, cast

from ssra_core import (
    Answer,
    AnswerSegment,
    ChannelCapabilities,
    Citation,
    GenerativeUIComponentName,
    IntentName,
    LocaleCode,
    McpErrorCode,
    NumericClaim,
    RiskTier,
    SSRAError,
)
from ssra_mcp_knowledge.ontology import load_tax_ontology
from ssra_security import HashChainedAuditLedger

from ssra_runtime.graphs.handoff import complete_envelope, execute_handoff_subgraph
from ssra_runtime.graphs.knowledge_qa import execute_knowledge_qa_subgraph
from ssra_runtime.graphs.self_service import execute_self_service_subgraph
from ssra_runtime.nodes.compose import compose_node, fit_and_structure_answer_text
from ssra_runtime.nodes.confirm import (
    ask_after_the_answer_node,
    confirm_or_execute_write_node,
    drop_unseen_confirmation,
)
from ssra_runtime.nodes.goals import GUIDES, may_ask
from ssra_runtime.nodes.guards import output_guard_node
from ssra_runtime.nodes.open_goals import (
    say_ask_for_the_rest,
    say_more_was_asked,
    say_open_goals,
)
from ssra_runtime.nodes.person_requests import sentence_spans
from ssra_runtime.nodes.planner import ROOM_FOR_SEVERAL, planned_steps
from ssra_runtime.nodes.policy_gate import policy_gate_node
from ssra_runtime.nodes.verifier import verify_plan_outcomes
from ssra_runtime.plan import (
    GoalState,
    OverTotalError,
    PlanRun,
    StepOutcome,
    UnplannedCallError,
    Verdict,
    outcome_of,
)
from ssra_runtime.safety_replies import SafetyReply, safety_reply
from ssra_runtime.state import ConversationGraphState
from ssra_runtime.tools import GovernedMcpGatewayClient

logger = logging.getLogger("ssra_runtime.parts")

_UNPLANNED_CALL = "UNPLANNED_CALL"
_PARAGRAPH = "\n\n"
# In a message with little room, an answer that is cut shorter than this says nothing any more.
_SHORTEST_ANSWER = 80
_FIGURE_RE = re.compile(r"\d+(?:\.\d+)?")
_BETWEEN_CLAUSES_RE = re.compile(r"[,;.?!؛؟،]|\b(?:and|plus|wa|w)\b|\sو", re.IGNORECASE)


def run_parts(
    state: ConversationGraphState,
    *,
    run: PlanRun,
    parts: list[ConversationGraphState],
    gateway: GovernedMcpGatewayClient,
    audit_ledger: HashChainedAuditLedger,
) -> ConversationGraphState:
    """Answer every part, and say what stays open. The error of the only goal is raised, unless the
    answer has words for it."""
    results: list[ConversationGraphState] = []
    try:
        budget = state.get("budget")
        for number, part in enumerate(parts):
            if budget is not None:
                budget.begin_part(len(parts) - number)
            result: ConversationGraphState = {
                **state,
                **part,
                "shares_the_turn": len(parts) > 1,
            }
            _run_part(result, run, gateway, audit_ledger)
            results.append(result)
    except UnplannedCallError as error:
        logger.error("unplanned_tool_call %s", error)
        return _safe_answer(state, run)
    turn = results[0] if len(results) == 1 else _merged(state, results)
    turn["redacted_user_text"] = state.get("redacted_user_text", "")
    turn["english_router_envelope"] = state.get("english_router_envelope")
    run.is_cut = run.is_cut or any(
        _leaves_a_topic_out(result) or _cuts_a_record_off(result) for result in results
    )
    faults = [fault for result in results for fault in _faults(result)]
    turn["verdict"] = run.verdict(faults)
    answer, fits = _joined_answer(turn, results, turn["verdict"])
    if answer is not None:
        if not fits:
            run.is_cut = True
            turn["verdict"] = run.verdict(faults)
        _apply(turn, _guarded(turn, answer))
        if turn.get("answer") is not answer:
            for goal in run.plan.goals:
                run.found_no_evidence(goal.goal_id)
            turn["verdict"] = run.verdict(faults)
        if withdrawn := drop_unseen_confirmation(turn):
            _apply(turn, withdrawn)
            run.withdraw_the_write()
            turn["verdict"] = run.verdict(faults)
    _complete_envelope(turn, run)
    return turn


def _faults(result: ConversationGraphState) -> list[str]:
    return (result.get("outcome_verification") or {}).get("faults", [])


def _apply(state: ConversationGraphState, update: dict[str, Any]) -> None:
    state.update(cast(ConversationGraphState, update))


def _complete_envelope(turn: ConversationGraphState, run: PlanRun) -> None:
    if envelope := turn.get("handoff_envelope"):
        turn["handoff_envelope"] = complete_envelope(
            envelope, run, turn.get("artifacts", []), turn.get("verdict")
        )


def _safe_answer(state: ConversationGraphState, run: PlanRun) -> ConversationGraphState:
    """End the turn as after a failure of the output guard. Nothing that was read is shown."""
    for goal in run.plan.goals:
        run.found_a_fault(goal.goal_id)
    turn: ConversationGraphState = {
        **state,
        "policy_decision": "ALLOW",
        "validator_feedback": _UNPLANNED_CALL,
        "safety_flags": sorted({*state.get("safety_flags", []), _UNPLANNED_CALL}),
        "verdict": run.verdict([_UNPLANNED_CALL]),
    }
    _apply(turn, compose_node(turn))
    return turn


# --- One pass ---------------------------------------------------------------------------------------
def _run_part(
    state: ConversationGraphState,
    run: PlanRun,
    gateway: GovernedMcpGatewayClient,
    audit_ledger: HashChainedAuditLedger,
) -> None:
    goal_ids = state.get("goal_ids", ())
    try:
        _act(state, run, gateway, audit_ledger)
    except SSRAError as error:
        if len(run.plan.goals) == 1 and not isinstance(error, OverTotalError):
            raise
        for goal_id in goal_ids:
            run.finish_goal(goal_id, outcome_of(error))
        return
    verification = verify_plan_outcomes(run.plan, state.get("artifacts", []))
    state["outcome_verification"] = verification.model_dump(mode="json")
    try:
        _apply(state, compose_node(state))
    except SSRAError as error:
        if len(run.plan.goals) == 1:
            raise
        # The tools ran, but a section that the answer must cite is not published. Nothing of this part
        # is shown, and the page gets no figure for a card. The other parts keep their answers, which may
        # hold the warning of a fraud.
        logger.warning("part_without_answer intent=%s code=%s", _intent_name(state), error.code)
        state["artifacts"] = []
        for goal_id in goal_ids:
            run.found_no_evidence(goal_id)
        return
    _apply(state, output_guard_node(state))
    if state.get("validator_feedback") and state.get("answer") is None:
        _apply(state, compose_node(state))
        _apply(state, output_guard_node(state))
    _apply(state, ask_after_the_answer_node(state, gateway))
    _apply(state, drop_unseen_confirmation(state))
    _record_end(state, run)


def _act(
    state: ConversationGraphState,
    run: PlanRun,
    gateway: GovernedMcpGatewayClient,
    audit_ledger: HashChainedAuditLedger,
) -> None:
    if state.get("tier") in (RiskTier.T1, RiskTier.T2, RiskTier.T3):
        if _was_refused(run):
            # Without a second try, one message counts as one refusal (`caller_watch.py`).
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Another personal request of this turn was refused",
                status_code=403,
            )
        state["is_limited"] = gateway.watch.is_limited(
            subject_ref=state.get("subject_ref"), conversation_id=state.get("thread_id")
        )
    _apply(state, policy_gate_node(state))
    match state.get("selected_subgraph"):
        case "knowledge_qa":
            _apply(state, execute_knowledge_qa_subgraph(state, gateway))
        case "self_service":
            _apply(state, execute_self_service_subgraph(state, gateway))
            _apply(state, confirm_or_execute_write_node(state, gateway, audit_ledger))
        case _:
            _apply(state, execute_handoff_subgraph(state))


def _intent_name(state: ConversationGraphState) -> str:
    intent = state.get("intent")
    return intent.intent.value if intent is not None else "unknown"


def _was_refused(run: PlanRun) -> bool:
    return any(
        run.outcome(step) is StepOutcome.NOT_ALLOWED and run.calls(step.step_id)
        for step in run.plan.steps
    )


def _waits_for_an_amount(state: ConversationGraphState) -> bool:
    return state.get("selected_subgraph") == "knowledge_qa" and bool(
        state.get("slots", {}).get("amount_needed")
    )


def _leaves_a_topic_out(state: ConversationGraphState) -> bool:
    """Tell whether an answer has a source for one topic of the question, and none for another.

    The search answers few topics at once. A topic counts only when a clause names it that is not about
    an answered one. In "quarterly instalments of business profit tax", two names fit one topic. And
    "My TIN is ready." asks for nothing.
    """
    answer = state.get("answer")
    if answer is None or answer.abstained or not state.get("retrieval_diagnostics"):
        return False
    ontology = load_tax_ontology()
    words = state.get("redacted_user_text", "")
    cited = {citation.section_anchor for citation in answer.citations}
    topics = {t.concept_id: t for t in ontology.link(words).concepts if t.evidenced_by}
    answered = {name for name, t in topics.items() if not cited.isdisjoint(t.evidenced_by)}
    clauses = [
        {topic.concept_id for topic in ontology.link(clause).concepts}
        for start, end in sentence_spans(words)
        if may_ask(words[start:end], locale=state.get("locale", LocaleCode.EN))
        for clause in _BETWEEN_CLAUSES_RE.split(words[start:end])
    ]
    others = [clause for clause in clauses if answered and answered.isdisjoint(clause)]
    return any(not clause.isdisjoint(topics) for clause in others)


def _cuts_a_record_off(state: ConversationGraphState) -> bool:
    """Tell whether the one text about several records was too long, so that the last may be missing."""
    answer = state.get("answer")
    records = {step.goal_id for step in planned_steps(state) if step.effect == "read"}
    return (
        len(records) > 1
        and answer is not None
        and any(segment.text.endswith("...") for segment in answer.segments[:1])
    )


def was_model_called(generation_trace: Mapping[str, Any] | None) -> bool:
    """Tell whether a text model was asked. Only a reply that a guard stopped leads to a second try."""
    return generation_trace is not None and (
        "prompt_version" in generation_trace
        or generation_trace.get("outcome") == "GUARD_REGENERATION"
    )


def _record_end(state: ConversationGraphState, run: PlanRun) -> None:
    """Record how the goals of a part ended that no tool call decided."""
    goal_ids = state.get("goal_ids", ())
    decision = state.get("policy_decision")
    if decision != "ALLOW":
        end = StepOutcome.HANDED_OVER if decision == "HANDOFF" else StepOutcome.NOT_ALLOWED
        for goal_id in goal_ids:
            run.finish_goal(goal_id, end)
        return
    has_card = state.get("pending_confirmation") is not None
    for step in planned_steps(state):
        if _waits_for_an_amount(state) or (has_card and step.effect == "write"):
            run.finish_goal(step.goal_id, StepOutcome.AWAITS_PERSON)
    answer = state.get("answer")
    for goal_id in goal_ids:
        if _faults(state):
            run.found_a_fault(goal_id)
        if answer is None or answer.abstained:
            run.found_no_evidence(goal_id)


def _shows_a_guide(state: ConversationGraphState) -> bool:
    intent = state.get("intent")
    return intent is not None and intent.intent in GUIDES and _is_answered(state)


# --- Joining ----------------------------------------------------------------------------------------
def _is_answered(result: ConversationGraphState) -> bool:
    answer = result.get("answer")
    return answer is not None and not answer.abstained


def _merged(
    state: ConversationGraphState, results: list[ConversationGraphState]
) -> ConversationGraphState:
    """Return the state of the turn, with what all parts read. The joined answer comes later."""
    allowed = [result for result in results if result.get("policy_decision") == "ALLOW"]
    # A request that only an officer may decide marks the whole turn, whatever was answered beside it.
    for_an_officer = [result for result in results if result.get("tier") == RiskTier.T4]
    highest = max(
        for_an_officer or allowed or results[:1],
        key=lambda result: result.get("tier", RiskTier.T0),
    )
    # A turn that answered something is handed over only if the person, or a policy, asks for it.
    handed_over = [result for result in results if result.get("policy_decision") == "HANDOFF"]
    if not handed_over and not any(map(_is_answered, results)):
        handed_over = [result for result in results if result.get("handoff_state")]
    traces = [trace for result in results if (trace := result.get("generation_trace"))]
    searches = [found for result in results if (found := result.get("retrieval_diagnostics"))]
    artifacts = {
        artifact.id: artifact for result in results for artifact in result.get("artifacts", [])
    }
    turn: ConversationGraphState = {
        **state,
        "tier": highest.get("tier", RiskTier.T0),
        "policy_decision": highest.get("policy_decision", "DENY"),
        "artifacts": list(artifacts.values()),
        "pending_confirmation": next(
            (pending for result in results if (pending := result.get("pending_confirmation"))), None
        ),
        "handoff_state": handed_over[0].get("handoff_state") if handed_over else None,
        "handoff_envelope": handed_over[0].get("handoff_envelope") if handed_over else None,
        "safety_flags": sorted({f for result in results for f in result.get("safety_flags", [])}),
        "generation_trace": max(
            traces,
            key=lambda trace: (trace.get("outcome") == "ACCEPTED", was_model_called(trace)),
            default=None,
        ),
        "retrieval_diagnostics": searches[0] if searches else None,
        "outcome_verification": {
            "blocker_codes": [
                code
                for result in results
                for code in (result.get("outcome_verification") or {}).get("blocker_codes", [])
            ]
        },
        "asking_part": next((r for r in results if _waits_for_an_amount(r)), None),
        "guide_part": next((r for r in results if _shows_a_guide(r)), None),
    }
    for result in results:
        if version := result.get("knowledge_snapshot_version"):
            turn["knowledge_snapshot_version"] = version
            turn["knowledge_snapshot_checksum"] = result.get("knowledge_snapshot_checksum")
            break
    return turn


def _joined_answer(
    turn: ConversationGraphState, results: list[ConversationGraphState], verdict: Verdict
) -> tuple[Answer | None, bool]:
    """Return the answer of the turn, or None when the answer of its only part says everything.

    The second value tells whether the message has room for every part, in full.
    """
    locale = turn.get("locale", LocaleCode.EN)
    max_len = turn.get("capabilities", ChannelCapabilities()).max_len
    is_alone = len(results) == 1
    still_open = {goal.goal_id: goal for goal in verdict.open_goals}

    def say(goals: Iterable[GoalState]) -> str:
        return say_open_goals(
            goals,
            turn.get("requests", {}),
            locale=locale,
            is_signed_in=turn.get("subject_ref") is not None,
        )

    paragraphs: list[list[AnswerSegment]] = []
    warnings: list[list[AnswerSegment]] = []
    shown: list[Answer] = []
    untold: list[GoalState] = []
    notice: Answer | None = None
    for result in results:
        answer = result.get("answer")
        goals = [
            goal
            for goal_id in result.get("goal_ids", ())
            if (goal := still_open.pop(goal_id, None))
        ]
        if answer is not None and result.get("policy_decision") == "HANDOFF":
            notice = notice or answer
        elif answer is not None and (is_alone or _speaks_for_itself(result)):
            shown.append(answer)
            place = warnings if _is_a_warning(result) else paragraphs
            if answer.segments not in place:
                place.append(answer.segments)
            explains_all = (answer.abstained or bool(_faults(result))) and not result.get(
                "pending_confirmation"
            )
            untold.extend(
                goal
                for goal in goals
                if not explains_all and goal.open_because is not StepOutcome.AWAITS_PERSON
            )
        else:
            untold.extend(goals)
    untold.extend(still_open.values())
    officer_notice = safety_reply(SafetyReply.OFFICER_NOTICE, locale)
    if notice is not None:
        shown.append(notice)
        paragraphs.append(notice.segments)
    elif not shown:
        # Somebody who only has to wait needs no officer.
        needs_an_officer = not untold or any(
            goal.open_because is not StepOutcome.OVER_TOTAL for goal in untold
        )
        if untold:
            paragraphs.append([AnswerSegment(text=say(untold))])
            untold = []
        if needs_an_officer:
            paragraphs.append([AnswerSegment(text=officer_notice)])
    # Beside a request that only an officer may decide, a warning of a fraud comes first.
    paragraphs = [*warnings, *paragraphs]
    if is_alone and shown and not untold and not verdict.is_cut:
        return None, True
    closing = say(untold)
    if verdict.is_cut:
        closing = f"{closing} {say_more_was_asked(locale)}".strip()
    # A warning about a contact is never cut to make room.
    keeps_its_length = {segment.text for segments in warnings for segment in segments}
    figures = {
        number.value
        for result in results
        if (answer := result.get("answer")) is not None and not result.get("retrieval_diagnostics")
        for number in answer.numbers
    }
    fitted = _fitted(
        paragraphs,
        closing,
        say_ask_for_the_rest(locale),
        {officer_notice: safety_reply(SafetyReply.OFFICER_NOTICE_SHORT, locale)},
        max_len=max_len,
        keeps_its_length=keeps_its_length,
        figures=figures,
    )
    visible = [answer for answer in shown if answer.segments in paragraphs[: fitted.paragraphs]]
    return _join(visible, fitted.segments), fitted.is_whole


def _is_a_warning(result: ConversationGraphState) -> bool:
    intent = result.get("intent")
    return intent is not None and intent.intent == IntentName.VERIFY_OFFICIAL_CHANNEL


def _speaks_for_itself(result: ConversationGraphState) -> bool:
    """Tell whether the text of a part belongs into an answer with several parts."""
    return (
        _is_answered(result)
        or result.get("pending_confirmation") is not None
        or _waits_for_an_amount(result)
        or (result.get("policy_decision") == "DENY" and result.get("is_limited", False))
    )


def _join(shown: list[Answer], segments: list[AnswerSegment]) -> Answer:
    answered = [answer for answer in shown if not answer.abstained]
    citations: dict[str, Citation] = {c.id: c for answer in answered for c in answer.citations}
    numbers: dict[str, NumericClaim] = {
        number.model_dump_json(): number for answer in answered for number in answer.numbers
    }
    components = [c for answer in [*answered, *shown] if (c := answer.ui_component)]
    card = next(
        (c for c in components if c.name == GenerativeUIComponentName.CONFIRM_ACTION_SHEET), None
    )
    return Answer(
        segments=segments,
        citations=list(citations.values()),
        numbers=list(numbers.values()),
        ui_component=card or (components[0] if components else None),
        is_estimate=any(answer.is_estimate for answer in answered),
        abstained=not answered,
    )


def _guarded(turn: ConversationGraphState, answer: Answer) -> dict[str, Any]:
    """Return the joined answer, or the safe one when a check stops it.

    What the assistant says about its own work needs no source, so it is checked by itself.
    """
    cited = [segment for segment in answer.segments if segment.citation_ids]
    own_words = [segment for segment in answer.segments if not segment.citation_ids]
    checked: list[Answer] = []
    if cited:
        checked.append(answer.model_copy(update={"segments": cited}))
    if own_words:
        checked.append(Answer(segments=own_words, abstained=True))
    for part in checked:
        update = output_guard_node({**turn, "answer": part, "regeneration_count": 1})
        if "answer" in update:
            return update
    return {"answer": answer, "citations": answer.citations}


# --- Room -------------------------------------------------------------------------------------------
class _Fitted(NamedTuple):
    segments: list[AnswerSegment]
    paragraphs: int
    """How many of the paragraphs are in the message."""
    is_whole: bool
    """False if something is missing that the person has to ask for again."""


def _fitted(
    paragraphs: list[list[AnswerSegment]],
    closing: str,
    short_closing: str,
    shorter: Mapping[str, str],
    *,
    max_len: int,
    keeps_its_length: set[str],
    figures: set[str],
) -> _Fitted:
    """Put the paragraphs and the closing sentences into one message of at most *max_len*.

    Answers with a source are shortened when they must be. What is said about open requests is not, but
    *shorter* has other words for some texts. In a message with little room, a figure of a record or of an
    estimate counts more than what stays open. Where there is room for several answers, one that had to be
    shortened may have lost what was asked, so the message then says to ask again.
    """
    has_room = max_len >= ROOM_FOR_SEVERAL

    def loses_a_figure(text: str, shortened: str) -> bool:
        return bool(
            figures.intersection(_FIGURE_RE.findall(text)) - {*_FIGURE_RE.findall(shortened)}
        )

    def joined(
        closing: str, *, may_cut: bool = True, blocks: list[list[AnswerSegment]] = paragraphs
    ) -> list[AnswerSegment] | None:
        blocks = [*blocks, [AnswerSegment(text=closing)]] if closing else blocks
        breaks = len(_PARAGRAPH) * (len(blocks) - 1) if has_room else 0
        flat = [segment for block in blocks for segment in block]
        room = max_len - breaks - (len(flat) - 1)
        fixed = [s for s in flat if not s.citation_ids or s.text in keeps_its_length]
        longest = _share(
            [len(s.text) for s in flat if s not in fixed],
            room - sum(len(segment.text) for segment in fixed),
        )
        if longest is not None and (not may_cut or longest < _SHORTEST_ANSWER):
            return None
        joined_segments: list[AnswerSegment] = []
        for number, block in enumerate(blocks):
            for segment in block:
                text = segment.text
                if longest is not None and segment not in fixed:
                    text = fit_and_structure_answer_text(text, longest)
                if closing and not has_room and loses_a_figure(segment.text, text):
                    return None
                if has_room and number and segment is block[0]:
                    text = f"{_PARAGRAPH}{text}"
                joined_segments.append(segment.model_copy(update={"text": text}))
        return joined_segments

    in_short = [
        [s.model_copy(update={"text": shorter.get(s.text, s.text)}) for s in block]
        for block in paragraphs
    ]
    everything = joined(closing, may_cut=False)
    if everything is not None:
        return _Fitted(everything, len(paragraphs), True)
    if has_room:
        says_it = short_closing in closing
        long_closing = closing if says_it else f"{closing} {short_closing}".strip()
        attempts = (
            (long_closing, paragraphs),
            (short_closing, paragraphs),
            (short_closing, in_short),
        )
    else:
        last_words = short_closing if closing else ""
        attempts = ((last_words, paragraphs), (last_words, in_short), ("", paragraphs))
    for last, blocks in attempts:
        if (shortened := joined(last, blocks=blocks)) is not None:
            return _Fitted(shortened, len(paragraphs), not has_room)
    first_only = joined(short_closing, blocks=paragraphs[:1]) or paragraphs[0]
    return _Fitted(first_only, 1, len(paragraphs) == 1)


def _share(lengths: list[int], room: int) -> int | None:
    """Return the longest text that each may have so that all fit, or None when they fit as they are."""
    for index, length in enumerate(sorted(lengths)):
        share = room // (len(lengths) - index)
        if length > share:
            return max(0, share)
        room -= length
    return None if room >= 0 else 0
