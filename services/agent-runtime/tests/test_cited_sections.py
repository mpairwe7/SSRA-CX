"""Every section of law that the runtime names by itself opens, and a receipt is no section (ADR-065)."""

from __future__ import annotations

import ast
import json
import logging
import re
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from ssra_core import (
    Answer,
    AnswerSegment,
    AuthLevel,
    ChannelCapabilities,
    ChannelName,
    Citation,
    LocaleCode,
    McpErrorCode,
    SSRAError,
    juba_today,
)
from ssra_mcp_knowledge.adapters import KnowledgeCorpusAdapter
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.graphs.conversation import compute_turn_faithfulness
from ssra_runtime.guardrails import validate_grounding
from ssra_runtime.legal_sections import LegalSection, cite
from ssra_runtime.nodes.guards import output_guard_node
from ssra_runtime.safety_replies import SafetyReply, safety_reply
from ssra_runtime.schemas import RuntimeTurnResponse
from ssra_security import PlannedCall, StopKind
from ssra_testing import make_conversation_event

ROOT = Path(__file__).resolve().parents[3]
RUNTIME = ROOT / "services" / "agent-runtime" / "src" / "ssra_runtime"
CHAT_UI = ROOT / "packages" / "chat-ui" / "src"
_SECTION_RE = re.compile(r"(?:Part|Chapter|Sec|Module|Slides|Reg)-[A-Za-z0-9]\S*")
_TYPESCRIPT_SECTION_RE = re.compile(r"""(?:sectionAnchor|section_anchor):\s*["']([^"']+)["']""")
# The names that fixed answers once had. None of them opens.
NO_SECTIONS = (
    "Part-IV-Sec-18-PAYE",
    "Part-IX-Withholding-Tax",
    "Sec-1-Cash-Free-Collection",
    "Sec-Cases",
    "Sec-Appointments",
    "Sec-Scam-Intake",
)


def _named_in_python(folder: Path) -> Iterator[tuple[str, str]]:
    """Yield each section name that stands in the code, with its place."""
    for path in sorted(folder.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _SECTION_RE.fullmatch(node.value):
                    yield node.value, f"{path.name}:{node.lineno}"
            elif isinstance(node, ast.keyword) and node.arg == "section_anchor":
                value = node.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    yield value.value, f"{path.name}:{value.lineno}"


def _named_in_typescript(folder: Path) -> Iterator[tuple[str, str]]:
    for path in sorted(folder.rglob("*.ts")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for name in _TYPESCRIPT_SECTION_RE.findall(line):
                yield name, f"{path.name}:{number}"


def _open(runtime: SSRAConversationRuntime, name: str) -> dict[str, Any]:
    return runtime.gateway.invoke_tool(
        server_name="knowledge",
        tool_name="get_section",
        arguments={"section_anchor": name},
        auth_level=AuthLevel.ANONYMOUS,
        subject_ref=None,
        call=PlannedCall.alone(),
    ).structured_content["section"]


def _not_opened(
    runtime: SSRAConversationRuntime, named: Iterator[tuple[str, str]]
) -> dict[str, str]:
    missing: dict[str, str] = {}
    for name, place in named:
        try:
            _open(runtime, name)
        except SSRAError as error:
            assert error.code == McpErrorCode.NOT_FOUND
            missing[place] = name
    return missing


@cache
def _reader() -> SSRAConversationRuntime:
    return SSRAConversationRuntime()


@pytest.fixture
def runtime() -> SSRAConversationRuntime:
    return _reader()


def test_every_section_named_in_the_code_opens(runtime: SSRAConversationRuntime) -> None:
    in_python = list(_named_in_python(RUNTIME))
    in_typescript = list(_named_in_typescript(CHAT_UI))
    assert {section.value for section in LegalSection} <= {name for name, _ in in_python}
    assert in_typescript
    assert _not_opened(runtime, iter([*in_python, *in_typescript])) == {}


@pytest.mark.parametrize("name", NO_SECTIONS)
def test_a_wrong_name_is_found(name: str, runtime: SSRAConversationRuntime, tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(f'cit = Citation(\n    section_anchor="{name}",\n)\n')
    (tmp_path / "b.py").write_text(f'class S:\n    PAYE = "{name}"\n')
    (tmp_path / "c.ts").write_text(f'const pack = {{ sectionAnchor: "{name}" }};\n')
    found = _not_opened(
        runtime, iter([*_named_in_python(tmp_path), *_named_in_typescript(tmp_path)])
    )
    assert found == {"a.py:2": name, "b.py:2": name, "c.ts:1": name}


@pytest.mark.parametrize("section", LegalSection)
def test_a_citation_has_the_words_of_its_section(
    section: LegalSection, runtime: SSRAConversationRuntime
) -> None:
    opened = _open(runtime, section)
    citation = cite(section, "cit_synthetic")
    assert citation.model_dump() == {
        "id": "cit_synthetic",
        "snapshot_version": runtime.gateway.get_active_knowledge_snapshot_version(),
        "doc_title": opened["doc_title"],
        "section_anchor": opened["section_anchor"],
        "effective_from": opened["effective_from"],
        "url": opened["url"],
    }


@pytest.mark.parametrize("section", LegalSection)
def test_no_section_of_a_fixed_answer_has_an_end_date(section: LegalSection) -> None:
    """A section with an end date would stop a fixed answer on that day, so someone must decide first."""
    assert KnowledgeCorpusAdapter().get_section(section_anchor=section, as_of=date.max)


def _ask(
    message: str,
    *,
    runtime: SSRAConversationRuntime | None = None,
    channel: ChannelName = ChannelName.WEB,
    max_len: int = 4096,
    locale: LocaleCode = LocaleCode.EN,
    **kwargs: Any,
) -> RuntimeTurnResponse:
    event = make_conversation_event(
        message, channel=channel, max_len=max_len, locale=locale, thread_id="thr_sections"
    )
    return (runtime or SSRAConversationRuntime()).run_turn(event, **kwargs)


def _assert_cites(turn: RuntimeTurnResponse, *sections: LegalSection) -> None:
    assert [citation.section_anchor for citation in turn.answer.citations] == list(sections)
    for citation in turn.answer.citations:
        opened = _open(_reader(), citation.section_anchor)
        for field in ("doc_title", "section_anchor", "effective_from", "url"):
            assert getattr(citation, field) == opened[field], field


@pytest.mark.parametrize("locale", (LocaleCode.EN, LocaleCode.AR))
@pytest.mark.parametrize(
    ("message", "sections"),
    (
        ("How much PAYE do I pay on a salary of 200000 SSP?", (LegalSection.PAYE,)),
        (
            "Calculate withholding tax on 100000 SSP for a contract",
            (LegalSection.WITHHOLDING_TAX,),
        ),
        ("Is etax.nra.gov.ss official?", (LegalSection.CASH_FREE_COLLECTION,)),
        ("Someone asked me for my OTP code", (LegalSection.CASH_FREE_COLLECTION,)),
        ("HELP", (LegalSection.TIN_REGISTRATION,)),
        ("How to contact SSRA", (LegalSection.OFFICIAL_SUPPORT,)),
    ),
)
def test_a_fixed_answer_cites_what_its_section_says(
    message: str, sections: tuple[LegalSection, ...], locale: LocaleCode
) -> None:
    _assert_cites(_ask(message, locale=locale), *sections)


def test_several_estimates_cite_one_section_each() -> None:
    turn = _ask("Calculate PAYE on a salary of 200000 SSP and withholding tax on 100000 SSP rent")
    _assert_cites(turn, LegalSection.PAYE, LegalSection.WITHHOLDING_TAX)


@pytest.mark.parametrize(
    "asked_for",
    ("customs duty for HS 8703.23 with CIF $10,000 USD", "customs tariff for HS 2203.00"),
)
def test_a_customs_figure_cites_the_rule_about_the_value(asked_for: str) -> None:
    turn = _ask(f"Calculate PAYE on 400,000 SSP and {asked_for}")
    _assert_cites(turn, LegalSection.PAYE, LegalSection.CUSTOMS_VALUATION)


def test_the_menu_of_a_simple_phone_cites_a_section_that_opens() -> None:
    _assert_cites(_ask("1", channel=ChannelName.USSD, max_len=182), LegalSection.TIN_REGISTRATION)


def test_the_answer_of_a_stopped_channel_cites_a_section_that_opens() -> None:
    runtime = SSRAConversationRuntime()
    runtime.gateway.stop_switches.stop(StopKind.CHANNEL, "web", reason="test", by="test")
    turn = _ask("What is PAYE?", runtime=runtime)
    assert turn.safety_flags == ["CHANNEL_PAUSED_KILL_SWITCH"]
    _assert_cites(turn, LegalSection.TIN_REGISTRATION)


# A section that is not published any more. The fixed texts that keep a person safe are given without it.
# An answer that states a rule of law is not.

Unpublish = Callable[..., None]


@pytest.fixture
def unpublish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Unpublish:
    """End sections yesterday, for the citations of fixed answers only."""

    def end(*sections: LegalSection) -> None:
        corpus = json.loads((ROOT / "knowledge" / "corpus" / "seed-documents.json").read_text())
        for chunk in corpus["chunks"]:
            if chunk["section_anchor"] in sections:
                chunk["effective_to"] = (juba_today() - timedelta(days=1)).isoformat()
        path = tmp_path / "corpus.json"
        path.write_text(json.dumps(corpus))
        adapter = KnowledgeCorpusAdapter(corpus_path=path)
        monkeypatch.setattr("ssra_runtime.legal_sections._collection", lambda: adapter)

    return end


_FRAUD = "A man told me to pay my tax into his personal bank account. Is this allowed?"
_SMS: dict[str, Any] = {"channel": ChannelName.SMS, "max_len": 160}
_USSD: dict[str, Any] = {"channel": ChannelName.USSD, "max_len": 182}
_SAFETY_TEXTS: tuple[tuple[str, dict[str, Any], LegalSection], ...] = (
    (_FRAUD, {}, LegalSection.CASH_FREE_COLLECTION),
    (_FRAUD, _SMS, LegalSection.CASH_FREE_COLLECTION),
    ("Someone asked me for my OTP code", {}, LegalSection.CASH_FREE_COLLECTION),
    ("Someone asked me for my OTP code", _SMS, LegalSection.CASH_FREE_COLLECTION),
    (
        "رجل يطلب مني رمز التحقق ويقول إنه من الهيئة",
        {"locale": LocaleCode.AR},
        LegalSection.CASH_FREE_COLLECTION,
    ),
    (
        "Is https://etax.nra.gov.ss.evil.example/pay an official SSRA payment portal?",
        {},
        LegalSection.CASH_FREE_COLLECTION,
    ),
    ("HELP", _SMS, LegalSection.TIN_REGISTRATION),
    ("How to contact SSRA", {}, LegalSection.OFFICIAL_SUPPORT),
    ("1", _USSD, LegalSection.TIN_REGISTRATION),
    ("What is PAYE?", {"is_stopped": True}, LegalSection.TIN_REGISTRATION),
)


def _decided(turn: RuntimeTurnResponse, runtime: SSRAConversationRuntime) -> dict[str, Any]:
    """What a turn said, decided and wrote down, without the ids of this one turn and its sources."""
    event = runtime.audit_ledger.events[-1]
    own = ("citation_ids", "trace_id", "artifact_ids", "plan_trace", "retrieval", "generation")
    return {
        "text": [segment.text for segment in turn.answer.segments],
        "abstained": turn.answer.abstained,
        "decision": turn.policy_decision,
        "flags": turn.safety_flags,
        "ticket": turn.handoff_ticket and turn.handoff_ticket.reason,
        "verified": turn.outcome_verified,
        "action": event.action,
        "event": {key: value for key, value in (event.payload or {}).items() if key not in own},
    }


@pytest.mark.parametrize(("message", "options", "section"), _SAFETY_TEXTS)
def test_a_safety_text_is_given_also_without_its_section(
    message: str,
    options: dict[str, Any],
    section: LegalSection,
    unpublish: Unpublish,
    caplog: pytest.LogCaptureFixture,
) -> None:
    options = dict(options)
    is_stopped = options.pop("is_stopped", False)

    def ask() -> tuple[RuntimeTurnResponse, SSRAConversationRuntime]:
        runtime = SSRAConversationRuntime()
        if is_stopped:
            runtime.gateway.stop_switches.stop(StopKind.CHANNEL, "web", reason="test", by="test")
        return _ask(message, runtime=runtime, **options), runtime

    before, runtime_before = ask()
    assert [citation.section_anchor for citation in before.citations] == [section]
    unpublish(section)
    with caplog.at_level(logging.WARNING, logger="ssra_runtime.legal_sections"):
        after, runtime_after = ask()
    assert after.answer.citations == after.citations == []
    assert [segment.citation_ids for segment in after.answer.segments] == [[]]
    assert _decided(after, runtime_after) == _decided(before, runtime_before)
    assert section.value in caplog.text


def test_a_warning_without_its_section_still_counts_in_the_watch_on_callers(
    unpublish: Unpublish,
) -> None:
    unpublish(LegalSection.CASH_FREE_COLLECTION)
    runtime = SSRAConversationRuntime()
    for _ in range(5):
        _ask(_FRAUD, runtime=runtime, auth_level=AuthLevel.T1_TIN_BOUND, subject_ref="sub_owner")
    assert runtime.gateway.watch.is_limited(subject_ref="sub_owner", conversation_id="thr_sections")


def test_a_warning_is_given_also_when_the_collection_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail() -> KnowledgeCorpusAdapter:
        raise FileNotFoundError("synthetic")

    monkeypatch.setattr("ssra_runtime.legal_sections._collection", fail)
    turn = _ask(_FRAUD)
    assert turn.policy_decision == "DENY"
    assert turn.answer.segments[0].text == safety_reply(
        SafetyReply.SENDER_NOT_CONFIRMED, LocaleCode.EN
    )
    assert LegalSection.CASH_FREE_COLLECTION.value in caplog.text


@pytest.mark.parametrize(
    ("message", "section"),
    (
        ("How much PAYE do I pay on a salary of 200000 SSP?", LegalSection.PAYE),
        (
            "Calculate withholding tax on 100000 SSP for a contract",
            LegalSection.WITHHOLDING_TAX,
        ),
        (
            "Estimate customs duty for HS 8703.23 with CIF $10,000 USD",
            LegalSection.CUSTOMS_VALUATION,
        ),
        ("Is etax.nra.gov.ss official?", LegalSection.CASH_FREE_COLLECTION),
    ),
)
def test_a_rule_of_law_is_not_stated_without_its_section(
    message: str, section: LegalSection, unpublish: Unpublish
) -> None:
    unpublish(section)
    with pytest.raises(SSRAError) as refused:
        _ask(message)
    assert refused.value.code == McpErrorCode.NOT_FOUND


def test_a_warning_without_its_section_stands_beside_an_estimate(unpublish: Unpublish) -> None:
    unpublish(LegalSection.CASH_FREE_COLLECTION)
    turn = _ask("Someone asked me for my OTP code. Calculate PAYE on a salary of 200000 SSP.")
    _assert_cites(turn, LegalSection.PAYE)
    text = " ".join(segment.text for segment in turn.answer.segments)
    assert "Do not pay money" in text
    assert "ESTIMATE ONLY" in text
    assert not [flag for flag in turn.safety_flags if "FAILED" in flag]


def test_the_output_guard_lets_only_the_warning_of_this_turn_pass_without_a_source(
    unpublish: Unpublish,
) -> None:
    unpublish(LegalSection.CASH_FREE_COLLECTION)
    turn = _ask("Someone asked me for my OTP code")
    warning = turn.answer.segments[0].text
    (artifact, *_) = turn.artifacts
    official = artifact.model_copy(
        update={
            "structured_content": {**artifact.structured_content, "status": "OFFICIAL_VERIFIED"}
        }
    )
    for text, artifacts, passes in (
        (warning, turn.artifacts, True),
        (f"{warning} The PAYE rate is zero.", turn.artifacts, False),
        ("Pay the officer in cash.", turn.artifacts, False),
        (warning, [], False),
        (f"OFFICIAL_VERIFIED: {artifact.structured_content['guidance']}", [official], False),
    ):
        update = output_guard_node(
            {
                "answer": _uncited(text),
                "artifacts": artifacts,
                "capabilities": ChannelCapabilities(),
                "regeneration_count": 1,
            }
        )
        assert ("answer" not in update) is passes, text


# Receipts: what the assistant did itself. The number comes from the action, and no law is behind it.

_ACTIONS = (
    ("Book an appointment at Juba HQ", "appointment_id"),
    ("Please open a support case for my eTax receipt", "case_id"),
    ("Report a scam caller demanding cash", "report_id"),
)


def _confirmed(
    message: str, *, max_len: int = 4096, runtime: SSRAConversationRuntime | None = None
) -> RuntimeTurnResponse:
    owner: dict[str, Any] = {
        "runtime": runtime or SSRAConversationRuntime(),
        "max_len": max_len,
        "auth_level": AuthLevel.T1_TIN_BOUND,
        "subject_ref": "sub_owner",
    }
    pending = _ask(message, **owner).pending_confirmation
    assert pending is not None
    return _ask(
        message,
        confirmation_token=pending.token,
        idempotency_key=pending.idempotency_key,
        **owner,
    )


@pytest.mark.parametrize("max_len", (160, 4096))
@pytest.mark.parametrize(("message", "number"), _ACTIONS)
def test_a_receipt_is_not_shown_as_a_source(message: str, number: str, max_len: int) -> None:
    turn = _confirmed(message, max_len=max_len)
    (artifact,) = turn.artifacts
    assert turn.answer.citations == turn.citations == []
    assert not turn.answer.abstained
    assert turn.outcome_verified is True
    assert turn.handoff_ticket is None
    assert not [flag for flag in turn.safety_flags if "FAILED" in flag]
    text = turn.answer.segments[0].text
    if max_len > 160:
        assert str(artifact.structured_content[number]) in text
    assert compute_turn_faithfulness(turn).otel_label == "receipt"
    assert compute_turn_faithfulness(turn).prometheus_score is None


def test_the_audit_log_and_the_replay_say_that_an_answer_is_a_receipt(
    unpublish: Unpublish,
) -> None:
    """An auditor looks for answers without a source, and a receipt needs none."""

    def marks(turn: RuntimeTurnResponse, runtime: SSRAConversationRuntime) -> tuple[Any, Any]:
        event = runtime.audit_ledger.events[-1]
        assert event.hash == turn.audit_event_hash
        assert event.payload is not None
        record = runtime.reconstruct_conversation(turn.thread_id)[-1]
        assert record.citations == []
        assert not record.abstained
        return event.payload["is_receipt"], record.is_receipt

    runtime = SSRAConversationRuntime()
    assert marks(_confirmed(_ACTIONS[0][0], runtime=runtime), runtime) == (True, True)
    unpublish(LegalSection.CASH_FREE_COLLECTION)
    runtime = SSRAConversationRuntime()
    warning = _ask("Someone asked me for my OTP code", runtime=runtime)
    assert marks(warning, runtime) == (False, False)


def _uncited(text: str) -> Answer:
    return Answer(segments=[AnswerSegment(text=text)])


def test_an_answer_without_a_source_passes_only_as_the_receipt_of_this_turn() -> None:
    receipt = "Support case case_1 (INQUIRY) exists only in this assistant."
    assert validate_grounding(
        _uncited(receipt), tool_artifacts=[], text_without_source=receipt
    ).passed
    for text, expected in (
        (receipt, None),
        (f"{receipt} The PAYE rate is zero.", receipt),
        ("Pay the officer in cash.", receipt),
    ):
        result = validate_grounding(_uncited(text), tool_artifacts=[], text_without_source=expected)
        assert not result.passed
        assert "zero citations" in (result.reason or "")


@pytest.mark.parametrize("name", ("cit_case_confirm", "cit_appt_confirm", "cit_scam_case"))
def test_a_receipt_cannot_pose_as_a_citation(name: str) -> None:
    citation = Citation(
        id=name,
        snapshot_version="2026.10.1",
        doc_title="SSRA Taxpayer Case Service",
        section_anchor="Sec-Cases",
        effective_from="2026-03-01",
    )
    answer = Answer(
        segments=[AnswerSegment(text="You owe nothing.", citation_ids=[name])],
        citations=[citation],
    )
    assert not validate_grounding(answer, tool_artifacts=[]).passed


@pytest.mark.parametrize(
    ("other", "section"),
    (
        ("Calculate PAYE on a salary of 200000 SSP.", LegalSection.PAYE),
        ("Calculate withholding tax on 100000 SSP for a contract.", LegalSection.WITHHOLDING_TAX),
    ),
)
@pytest.mark.parametrize("warning_first", (True, False))
def test_a_missing_section_keeps_only_its_own_part_back(
    other: str, section: LegalSection, warning_first: bool, unpublish: Unpublish
) -> None:
    unpublish(section)
    warned = "Someone asked me for my OTP code."
    message = f"{warned} {other}" if warning_first else f"{other} {warned}"
    runtime = SSRAConversationRuntime()
    turn = _ask(message, runtime=runtime)
    first, *rest = (segment.text for segment in turn.answer.segments)
    assert "Do not pay money" in first
    # Neither the figure nor the section of the other part is given, and the person is told.
    assert "could not prepare" in " ".join(rest)
    assert "ESTIMATE" not in " ".join([first, *rest])
    assert section not in {citation.section_anchor for citation in turn.citations}
    assert {artifact.tool for artifact in turn.artifacts} == {"verify_payment_account"}
    assert not turn.outcome_verified
