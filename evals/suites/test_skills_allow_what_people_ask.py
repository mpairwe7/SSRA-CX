"""The skill policy stops no step that the assistant plans for a question of a person (ADR-067)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ssra_core import AuthLevel, LocaleCode
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.nodes import planner
from ssra_runtime.nodes.understand import understand_node
from ssra_runtime.skill_policy import SKILL_POLICY, SkillFacts, refused_by_skill
from ssra_runtime.state import ConversationGraphState
from ssra_testing import make_conversation_event

_DATASETS = Path(__file__).resolve().parents[1] / "datasets"
_SIGNED_IN: dict[str, Any] = {
    "auth_level": AuthLevel.T1_TIN_BOUND,
    "subject_ref": "sub_taxpayer_deng_02",  # The mock customs system has a declaration for this one.
}
# Questions that need several tools, or a tool that no question of the datasets needs.
_COMPOUND = (
    "Check my balance and my filing status and my TCC status",
    "What is my balance? Calculate PAYE on 500,000 SSP. How do I register for a TIN?",
    "What is the status of my customs declaration at Nimule?",
    "How do I get a TCC? What is the customs duty on HS 8703.23 with CIF 9,000 USD?",
    "What is the tariff for HS 8703.23?",
    "Calculate PAYE on 500,000 SSP and withholding tax on 200,000 SSP",
    "Is the sender +211912345678 a real SSRA number?",
    "Is the account 1234567890 official? How do I file PAYE?",
    "Is https://etax.nra.gov.ss/ real?",
    "Waive my penalty",
)
_ACTIONS = (
    "Please open a support case for my eTax receipt",
    "Book an appointment at Juba HQ",
    "Report a scam: +211 999 000 111 asked me for cash",
)


def _questions() -> Iterator[tuple[str, str]]:
    """Yield the questions of the open split `dev`. The split `test` stays closed."""
    for file in sorted(_DATASETS.glob("*.json")):
        for row in json.loads(file.read_text(encoding="utf-8")).get("cases", []):
            if row["split"] == "dev":
                text = row.get("text") or row.get("query") or row.get("question")
                yield text, row.get("locale") or row.get("language") or "en"
    yield from ((text, "en") for text in (*_COMPOUND, *_ACTIONS))


def test_no_planned_step_is_outside_its_skill() -> None:
    questions = list(dict.fromkeys(_questions()))
    refused: list[tuple[str, str, int, list[str]]] = []
    planned: set[str] = set()
    for text, locale in questions:
        state: ConversationGraphState = {
            "locale": LocaleCode(locale),
            "raw_user_text": text,
            "redacted_user_text": text,
            "slots": {},
            "workflow_stack": [],
            "auth_level": AuthLevel.T1_TIN_BOUND,
            "subject_ref": _SIGNED_IN["subject_ref"],
        }
        run = understand_node(state)["plan_run"]
        for step in run.plan.steps:
            if step.kind != "tool":
                continue
            planned.add(step.tool)
            intent = run.plan.intent_of(step.goal_id).value
            facts = SkillFacts(
                intent=intent,
                tool=step.tool,
                auth_level=AuthLevel.T1_TIN_BOUND,
                calls_before=step.max_calls - 1,
                argument_names=(),
                arguments=(),
            )
            if checks := SKILL_POLICY.refusals(facts):
                refused.append((intent, step.tool, step.max_calls, sorted(checks)))
    assert len(questions) > 900, "the datasets were not read"
    used = {tool for skill in SKILL_POLICY.skills.values() for tool in skill.tools}
    assert planned == used, "a skill has a tool that no question here needs, or nothing was planned"
    assert refused == []


def test_the_calls_themselves_pass_with_their_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each argument says where it comes from, also when the action is done after a confirmation."""
    refused: list[frozenset[str]] = []

    def note(checks: frozenset[str]) -> Exception:
        refused.append(checks)
        return refused_by_skill(checks)

    monkeypatch.setattr(planner, "refused_by_skill", note)
    runtime = SSRAConversationRuntime()
    called: set[str] = set()
    for number, text in enumerate((*_COMPOUND, *_ACTIONS)):
        event = make_conversation_event(text, thread_id=f"thr_skill_{number}")
        turn = runtime.run_turn(event, **_SIGNED_IN)
        if pending := turn.pending_confirmation:
            turn = runtime.run_turn(
                event,
                **_SIGNED_IN,
                confirmation_token=pending.token,
                idempotency_key=pending.idempotency_key,
            )
        called |= {f"{artifact.server}.{artifact.tool}" for artifact in turn.artifacts}
    assert refused == []
    used = {tool for skill in SKILL_POLICY.skills.values() for tool in skill.tools}
    assert called == used
