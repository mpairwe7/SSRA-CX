"""An answer reads the tax facts of all its sections in one tool call, far from the limit of a turn."""

from __future__ import annotations

import pytest
import ssra_runtime.graphs.knowledge_qa as knowledge_qa_module
from ssra_rules import TaxFactsRegistry
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.schemas import RuntimeTurnResponse
from ssra_testing import make_conversation_event

EXCISE = "Chapter-XV-Excise-Tax-Schedule"
CUSTOMS = "Part-V-Sec-12-Customs-Valuation-FX"

ASK_EXCISE = "What are the excise tax rates in South Sudan?"
ASK_CUSTOMS = "What are the customs duty rates for imports?"


def _ask(question: str) -> RuntimeTurnResponse:
    return SSRAConversationRuntime().run_turn(make_conversation_event(question))


def _tools(turn: RuntimeTurnResponse) -> list[str]:
    return [f"{art.server}.{art.tool}" for art in turn.artifacts]


@pytest.mark.parametrize(
    ("question", "section", "a_fact"),
    [
        (ASK_EXCISE, EXCISE, "excise.beer_2203.rate_percent"),
        (ASK_CUSTOMS, CUSTOMS, "customs.fish_ch03.rate_percent"),
    ],
)
def test_a_section_with_many_facts_takes_one_search_and_one_reading(
    question: str, section: str, a_fact: str
) -> None:
    turn = _ask(question)
    assert turn.answer.abstained is False
    assert [cit.section_anchor for cit in turn.citations] == [section]
    assert _tools(turn) == ["knowledge.search_knowledge", "tax-facts.list_tax_facts"]
    assert len(turn.answer.numbers) == 15
    assert a_fact in {number.source_ref for number in turn.answer.numbers}


def test_each_fact_keeps_its_own_record_date_and_source() -> None:
    facts = _ask(ASK_EXCISE).artifacts[-1].structured_content["facts"]
    registry = TaxFactsRegistry.from_yaml_file()
    for entry in facts:
        fact = registry.get_fact(entry["key"])
        assert entry["record_id"] == f"tax_fact:{fact.key}:{fact.version}"
        assert entry["as_of"] == entry["effective_from"] == fact.effective_from.isoformat()
        assert entry["legal_ref"] == fact.legal_ref


def test_a_section_may_name_more_facts_than_a_turn_has_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = tuple(
        fact.key
        for fact in TaxFactsRegistry.from_yaml_file().list_facts()
        if fact.key.startswith(("bpt.", "excise.", "gaming."))
    )
    assert len(keys) == 20
    monkeypatch.setattr(knowledge_qa_module, "_ANCHOR_TO_TAX_FACT_KEYS", {EXCISE: keys})
    turn = _ask(ASK_EXCISE)
    assert turn.answer.abstained is False
    assert tuple(number.source_ref for number in turn.answer.numbers) == keys


def test_two_long_sections_are_both_answered_and_no_fact_is_lost_between_two_readings() -> None:
    turn = _ask("What are the excise tax rates and what are the customs valuation CIF rules?")
    assert turn.answer.abstained is False
    assert {cit.section_anchor for cit in turn.citations} == {EXCISE, CUSTOMS}
    assert _tools(turn) == ["knowledge.search_knowledge", *["tax-facts.list_tax_facts"] * 2]
    read = [number.source_ref for number in turn.answer.numbers]
    assert len(read) == len(set(read)) == 15 + 15


def test_a_section_without_an_approved_fact_is_not_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The text of the section states a figure that nobody approved, so an officer takes over."""
    keys = ("excise.beer_2203.rate_percent", "excise.not_approved.rate_percent")
    monkeypatch.setattr(knowledge_qa_module, "_ANCHOR_TO_TAX_FACT_KEYS", {EXCISE: keys})
    turn = _ask(ASK_EXCISE)
    assert turn.answer.abstained is True
    assert turn.answer.numbers == []
    assert turn.outcome_verified is None
