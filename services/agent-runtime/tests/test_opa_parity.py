"""Differential OPA Rego vs Python policy_gate parity tests (`FLOW-G01`, Invariant 6)."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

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
