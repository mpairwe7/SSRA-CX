"""The trial of the evidence-decision check (ADR-041) reports good, bad and broken servers truthfully."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import ssra_runtime.retrieval.evidence_decisions as ed

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from eval_retrieval import (  # pyright: ignore[reportMissingImports]
    load_off_topic,
    load_split,
    run_decision_trial,
)

Reply = Callable[[httpx.Request], httpx.Response]


def _cases() -> list[dict[str, Any]]:
    return [case for case in load_split("dev") if case["locale"] == "en"][:15]


def _decisions(relevant: float) -> Reply:
    def reply(request: httpx.Request) -> httpx.Response:
        passages = json.loads(request.content)["passages"]
        decisions = [
            {
                "passage_id": passage["passage_id"],
                "relevant": relevant,
                "answers_question": 0.5,
                "contains_instructions": 0.0,
            }
            for passage in passages
        ]
        return httpx.Response(200, json={"model": "jev-1.16.0", "decisions": decisions})

    return reply


def _try_out(monkeypatch: pytest.MonkeyPatch, reply: Reply, cases: list[dict[str, Any]]) -> Any:
    client = ed.EvidenceDecisionClient(
        gateway_base_url="http://agentgateway:8090/v1", transport=httpx.MockTransport(reply)
    )
    monkeypatch.setenv("SSRA_DECISION_MODE", "enforce")
    monkeypatch.setattr(ed, "get_default_decision_client", lambda: client)
    return run_decision_trial(cases)


def test_a_server_that_finds_nothing_relevant_is_not_better(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trial = _try_out(monkeypatch, _decisions(relevant=0.0), _cases())
    assert trial.verdict.startswith("NOT BETTER")
    assert sum(trial.after) < sum(trial.before)
    assert trial.newly_refused > 0


def test_a_server_that_rejects_what_must_be_refused_is_better(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    off_topic_but_answered = [
        {**case, "expected_abstained": True, "expected_anchors": []} for case in _cases()
    ]
    trial = _try_out(monkeypatch, _decisions(relevant=0.0), off_topic_but_answered)
    assert trial.verdict.startswith("BETTER")


def test_a_server_that_fails_makes_the_trial_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    trial = _try_out(monkeypatch, lambda _request: httpx.Response(502), _cases())
    assert trial.verdict.startswith("INCOMPLETE")
    assert trial.before == trial.after


def test_a_language_that_may_not_be_sent_is_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    arabic = [case for case in load_off_topic("dev") if case["locale"] == "ar"]
    arabic += [case for case in load_split("dev") if case["locale"] == "ar"]
    trial = _try_out(monkeypatch, _decisions(relevant=0.9), arabic)
    assert arabic
    assert trial.before == []
    assert trial.statuses == {"language not sent": len(arabic)}
