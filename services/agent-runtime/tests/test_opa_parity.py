"""Differential OPA Rego vs Python policy_gate parity tests (`FLOW-G01`, Invariant 6)."""

from __future__ import annotations

import importlib.util
import itertools
import sys
import types
from pathlib import Path

import pytest
from ssra_core import AuthLevel, RiskTier
from ssra_runtime.nodes.policy_gate import evaluate_opa_policy
from ssra_runtime.step_policy import StepFacts, decide_step

ROOT = Path(__file__).resolve().parents[3]


def _load_verifier() -> types.ModuleType:
    path = ROOT / "tools" / "verify_opa_policy_parity.py"
    spec = importlib.util.spec_from_file_location("verify_opa_policy_parity", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    prev = sys.modules.get(spec.name)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        if prev is None:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = prev
    return mod


def test_opa_rego_and_python_policy_gate_full_cartesian_parity() -> None:
    verifier = _load_verifier()
    summary = verifier.verify_opa_parity()
    assert summary["cases_verified"] == 500
    assert summary["rego_rules_parsed"] >= 9


def test_opa_rego_undefined_optional_key_semantics_caught_by_parser() -> None:
    verifier = _load_verifier()
    fragile_rego = """
package ssra.policy_gate
import rego.v1
default decision := "DENY"
decision := "ALLOW" if {
    input.tier == "T0"
    input.intent != "human_handoff"
    not input.rate_limited
}
"""
    default_dec, rules = verifier.parse_policy_gate_rego(fragile_rego)
    assert (
        verifier.evaluate_parsed_rego(default_dec, rules, {"tier": "T0", "rate_limited": False})
        == "DENY"
    )


def test_opa_rego_parser_rejects_unreachable_unsupported_condition() -> None:
    verifier = _load_verifier()
    bad_rego = """
package ssra.policy_gate
import rego.v1
default decision := "DENY"
decision := "ALLOW" if {
    input.tier == "T99"
    unsupported_builtin(input.tier)
}
"""
    with pytest.raises(ValueError, match="Unsupported Rego condition"):
        verifier.parse_policy_gate_rego(bad_rego)


def test_opa_rego_conflict_detector_catches_conflicting_rules() -> None:
    verifier = _load_verifier()
    conflicting_rego = """
package ssra.policy_gate
import rego.v1
default decision := "DENY"
decision := "HANDOFF" if {
    input.intent == "human_handoff"
    not input.rate_limited
}
decision := "ALLOW" if {
    input.tier == "T1"
    not input.rate_limited
}
"""
    default_dec, rules = verifier.parse_policy_gate_rego(conflicting_rego)
    with pytest.raises(RuntimeError, match="eval_conflict_error"):
        verifier.evaluate_parsed_rego(
            default_dec,
            rules,
            {
                "tier": "T1",
                "auth_level": "T1_TIN_BOUND",
                "subject_ref": "sub_1",
                "intent": "human_handoff",
                "rate_limited": False,
            },
        )


def test_the_step_policy_and_its_python_twin_agree_on_every_input() -> None:
    summary = _load_verifier().verify_step_policy_parity()
    assert summary["cases_verified"] == 2 * 5 * len(AuthLevel) * 2 * 2**5


def test_a_step_policy_that_differs_is_found(tmp_path: Path) -> None:
    verifier = _load_verifier()
    rules = verifier.STEP_REGO_PATH.read_text(encoding="utf-8")
    weaker = rules.replace('    input.approval == "GIVEN"\n', "")
    assert weaker != rules
    changed = tmp_path / "plan_step.rego"
    changed.write_text(weaker, encoding="utf-8")
    with pytest.raises((AssertionError, RuntimeError)):
        verifier.verify_step_policy_parity(changed)


@pytest.mark.parametrize(
    "condition",
    ['input.plan == "EMERGENCY"', 'input.channel == "branch"', 'input.approval == "WAIVED"'],
)
def test_a_step_rule_about_something_that_nobody_compares_is_found(
    condition: str, tmp_path: Path
) -> None:
    verifier = _load_verifier()
    rules = verifier.STEP_REGO_PATH.read_text(encoding="utf-8")
    rule = f'\ndecision := "ALLOW" if {{\n    input.tier == "T4"\n    {condition}\n}}\n'
    changed = tmp_path / "plan_step.rego"
    changed.write_text(rules + rule, encoding="utf-8")
    with pytest.raises(AssertionError, match=r"does not cover"):
        verifier.verify_step_policy_parity(changed)


def test_the_step_policy_is_never_looser_than_the_policy_of_the_request() -> None:
    allowed = 0
    for tier, auth, subject in itertools.product(RiskTier, AuthLevel, (None, "sub_owner")):
        facts = StepFacts(
            tier=tier,
            auth_level=auth,
            subject_ref=subject,
            is_registered=True,
            is_planned=True,
            has_budget=True,
            is_approved=True,
        )
        if decide_step(facts) == "ALLOW":
            allowed += 1
            assert (
                evaluate_opa_policy(
                    tier=tier, auth_level=auth, subject_ref=subject, intent_name=None
                )
                == "ALLOW"
            )
    assert allowed
