"""The contracts in Python, TypeScript and JSON Schema come from one generator and refuse the same data."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import types
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import ValidationError
from ssra_core import HandoffEnvelope, HandoffGoal, HandoffTicket, IntentName

ROOT = Path(__file__).resolve().parents[3]


def _generator() -> types.ModuleType:
    path = ROOT / "tools" / "codegen" / "generate_contracts.py"
    spec = importlib.util.spec_from_file_location("generate_contracts", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _without_layout(source: str) -> str:
    return re.sub(r",(?=[)\]}])", "", re.sub(r"\s", "", source))


def _envelope(**changes: Any) -> dict[str, Any]:
    envelope = HandoffEnvelope(
        ticket=HandoffTicket(
            conversation_id="thr_1", reason="USER_REQUEST", queue="DOMESTIC_TAX", summary="s"
        ),
        subject_ref_masked="••••1234",
        plan_digest="a" * 64,
        goals=[
            HandoffGoal(goal_id="g1", intent=IntentName.GET_BALANCE, state="reached"),
            HandoffGoal(
                goal_id="g2", intent=IntentName.CREATE_CASE, state="open", reason="not_run"
            ),
        ],
        evidence_ids=["art_1"],
    )
    return {**envelope.model_dump(mode="json"), **changes}


def _check_json_schema(envelope: dict[str, Any]) -> None:
    path = ROOT / "packages" / "contracts" / "schemas" / "agent-io.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.validate(envelope, {**schema, "$ref": "#/$defs/HandoffEnvelope"})


def test_the_generated_files_are_in_step_with_the_generator() -> None:
    generator = _generator()
    digest = generator.compute_schema_bundle_digest()
    written_py = generator.PY_OUT.read_text(encoding="utf-8")
    written_ts = generator.TS_OUT.read_text(encoding="utf-8")
    assert ast.dump(ast.parse(written_py)) == ast.dump(ast.parse(generator.render_py(digest)))
    assert _without_layout(written_ts) == _without_layout(generator.render_ts(digest))


@pytest.mark.parametrize("masked", ["••••1234", "••••", None])
def test_a_masked_reference_is_accepted(masked: str | None) -> None:
    envelope = _envelope(subject_ref_masked=masked)
    assert HandoffEnvelope.model_validate(envelope).subject_ref_masked == masked
    _check_json_schema(envelope)


@pytest.mark.parametrize(
    "broken",
    [
        {"subject_ref_masked": "sub_taxpayer_amina_01"},
        {"subject_ref_masked": "1002001234"},
        {"subject_ref_masked": "••••1002001234"},
        {"envelope_version": "2.0"},
        {"plan_digest": "what the person wrote"},
        {"goals": [{"goal_id": "g1", "intent": "get_balance", "state": "done"}]},
        {
            "goals": [
                {"goal_id": "g1", "intent": "get_balance", "state": "open", "reason": "My TIN"}
            ]
        },
    ],
)
def test_python_and_json_schema_refuse_the_same_envelope(broken: dict[str, Any]) -> None:
    envelope = _envelope(**broken)
    with pytest.raises(ValidationError):
        HandoffEnvelope.model_validate(envelope)
    with pytest.raises(jsonschema.ValidationError):
        _check_json_schema(envelope)
