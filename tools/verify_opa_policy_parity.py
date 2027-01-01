#!/usr/bin/env python3
"""Differential OPA Rego vs Python Parity Verifier (`FLOW-G01`, Invariant 6).

Parses `ai/policies/policy_gate.rego` directly (never mirrors it), detects any conflicting
complete-rule outputs (`eval_conflict_error`), optionally cross-checks against the native `opa`
binary when available on PATH, and asserts 100% decision equivalence against
`ssra_runtime.nodes.policy_gate.evaluate_opa_policy` across the full Cartesian input matrix. Does the
same for `ai/policies/plan_step.rego` and `ssra_runtime.step_policy.decide_step` (ADR-062).
"""

from __future__ import annotations

import itertools
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ssra_core import AuthLevel, IntentName, RiskTier
from ssra_runtime.nodes.policy_gate import evaluate_opa_policy
from ssra_runtime.step_policy import StepFacts, decide_step

ROOT = Path(__file__).resolve().parents[1]
REGO_PATH = ROOT / "ai" / "policies" / "policy_gate.rego"
STEP_REGO_PATH = ROOT / "ai" / "policies" / "plan_step.rego"

_DEFAULT_RE = re.compile(r'^default\s+decision\s*:=\s*"([A-Z_]+)"\s*$')
_RULE_START_RE = re.compile(r'^decision\s*:=\s*"([A-Z_]+)"\s+if\s*\{\s*$')
_EQ_RE = re.compile(r'^input\.([a-z_]+)\s*(==|!=)\s*"([^"]+)"$')
_IN_SET_RE = re.compile(r"^(not\s+)?input\.([a-z_]+)\s+in\s+\{([^}]+)\}$")
_NOT_BOOL_RE = re.compile(r"^not\s+input\.([a-z_]+)$")
_OBJ_GET_NULL_RE = re.compile(r'^object\.get\(input,\s*"([a-z_]+)",\s*null\)\s*(==|!=)\s*null$')
_OBJ_GET_STR_RE = re.compile(r'^object\.get\(input,\s*"([a-z_]+)",\s*null\)\s*(==|!=)\s*"([^"]+)"$')


@dataclass(frozen=True)
class RegoDecisionRule:
    decision: str
    conditions: tuple[str, ...]


def _validate_rego_condition(cond: str) -> None:
    if (
        _EQ_RE.match(cond)
        or _IN_SET_RE.match(cond)
        or _NOT_BOOL_RE.match(cond)
        or _OBJ_GET_NULL_RE.match(cond)
        or _OBJ_GET_STR_RE.match(cond)
    ):
        return
    raise ValueError(f"Unsupported Rego condition expression: {cond!r}")


def parse_policy_gate_rego(rego_text: str) -> tuple[str, list[RegoDecisionRule]]:
    """Parse `default decision` and every `decision := ... if { ... }` block from Rego v1."""
    default_decision: str | None = None
    rules: list[RegoDecisionRule] = []
    current_decision: str | None = None
    current_conds: list[str] = []

    for raw_line in rego_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith(("package ", "import ")):
            continue
        if current_decision is None:
            m_def = _DEFAULT_RE.match(line)
            if m_def:
                default_decision = m_def.group(1)
                continue
            m_rule = _RULE_START_RE.match(line)
            if m_rule:
                current_decision = m_rule.group(1)
                current_conds = []
                continue
            raise ValueError(f"Unsupported Rego top-level statement in policy_gate.rego: {line!r}")
        if line == "}":
            rules.append(
                RegoDecisionRule(decision=current_decision, conditions=tuple(current_conds))
            )
            current_decision = None
            current_conds = []
        else:
            _validate_rego_condition(line)
            current_conds.append(line)

    if current_decision is not None:
        raise ValueError("Unclosed Rego rule block in policy_gate.rego")
    if default_decision is None or not rules:
        raise ValueError("Missing default decision or decision rules in policy_gate.rego")
    return default_decision, rules


def _eval_rego_condition(cond: str, inp: dict[str, Any]) -> bool:
    if m := _EQ_RE.match(cond):
        field, op, val = m.group(1), m.group(2), m.group(3)
        if field not in inp:
            return False
        actual = inp[field]
        return (actual == val) if op == "==" else (actual != val)
    if m := _IN_SET_RE.match(cond):
        negated, field, raw_items = bool(m.group(1)), m.group(2), m.group(3)
        members = {item.strip().strip('"') for item in raw_items.split(",") if item.strip()}
        if field not in inp:
            return negated
        in_set = inp[field] in members
        return (not in_set) if negated else in_set
    if m := _NOT_BOOL_RE.match(cond):
        return not bool(inp.get(m.group(1), False))
    if m := _OBJ_GET_NULL_RE.match(cond):
        field, op = m.group(1), m.group(2)
        val = inp.get(field, None)
        return (val is None) if op == "==" else (val is not None)
    if m := _OBJ_GET_STR_RE.match(cond):
        field, op, val = m.group(1), m.group(2), m.group(3)
        actual = inp.get(field, None)
        return (actual == val) if op == "==" else (actual != val)
    raise ValueError(f"Unsupported Rego condition expression: {cond!r}")


def evaluate_parsed_rego(
    default_decision: str,
    rules: list[RegoDecisionRule],
    inp: dict[str, Any],
) -> str:
    """Evaluate parsed Rego rules with strict OPA complete-rule conflict detection."""
    matched: set[str] = set()
    for rule in rules:
        if all(_eval_rego_condition(c, inp) for c in rule.conditions):
            matched.add(rule.decision)
    if len(matched) > 1:
        raise RuntimeError(
            f"OPA eval_conflict_error: multiple distinct decisions {sorted(matched)} for input={inp}"
        )
    return next(iter(matched)) if matched else default_decision


def _eval_with_native_opa(
    rego_path: Path, cases: list[dict[str, Any]], *, package: str = "policy_gate"
) -> list[str] | None:
    opa_bin = shutil.which("opa")
    if not opa_bin:
        return None
    results: list[str] = []
    for inp in cases:
        proc = subprocess.run(  # noqa: S603
            [
                opa_bin,
                "eval",
                "--format",
                "json",
                "--data",
                str(rego_path.resolve()),
                "--stdin-input",
                f"data.ssra.{package}.decision",
            ],
            input=json.dumps(inp),
            text=True,
            capture_output=True,
            check=True,
        )
        parsed = json.loads(proc.stdout)
        results.append(str(parsed["result"][0]["expressions"][0]["value"]))
    return results


def verify_opa_parity(rego_path: Path = REGO_PATH) -> dict[str, Any]:
    """Assert 100% parity between `policy_gate.rego` and `evaluate_opa_policy` over the full Cartesian input matrix."""
    rego_text = rego_path.read_text(encoding="utf-8")
    default_decision, rules = parse_policy_gate_rego(rego_text)

    tiers = list(RiskTier)
    auth_levels = list(AuthLevel)
    subject_refs: list[str | None] = [None, "sub_taxpayer_amina_01"]
    intents: list[IntentName | None] = [
        None,
        IntentName.KNOWLEDGE_QA,
        IntentName.HUMAN_HANDOFF,
    ]
    rate_flags = [False, True]

    inputs: list[dict[str, Any]] = []
    expected_py: list[str] = []
    for tier, auth, sub, intent, rl in itertools.product(
        tiers, auth_levels, subject_refs, intents, rate_flags
    ):
        inp: dict[str, Any] = {
            "tier": tier.value,
            "auth_level": auth.value,
            "subject_ref": sub,
            "intent": intent.value if intent is not None else None,
            "rate_limited": rl,
        }
        py_dec = evaluate_opa_policy(
            tier=tier,
            auth_level=auth,
            subject_ref=sub,
            intent_name=intent,
            rate_limited=rl,
        )
        rego_dec = evaluate_parsed_rego(default_decision, rules, inp)
        if py_dec != rego_dec:
            raise AssertionError(
                f"OPA parity mismatch for {inp}: python={py_dec!r} vs rego={rego_dec!r}"
            )
        inputs.append(inp)
        expected_py.append(py_dec)
        if intent is None or sub is None:
            omitted_inp: dict[str, Any] = {
                "tier": tier.value,
                "auth_level": auth.value,
                "rate_limited": rl,
            }
            if sub is not None:
                omitted_inp["subject_ref"] = sub
            if intent is not None:
                omitted_inp["intent"] = intent.value
            omitted_dec = evaluate_parsed_rego(default_decision, rules, omitted_inp)
            if py_dec != omitted_dec:
                raise AssertionError(
                    f"OPA omitted-key parity mismatch for {omitted_inp}: python={py_dec!r} vs rego={omitted_dec!r}"
                )
            inputs.append(omitted_inp)
            expected_py.append(py_dec)

    native_results = _eval_with_native_opa(rego_path, inputs)
    if native_results is not None:
        for inp, py_dec, native_dec in zip(inputs, expected_py, native_results, strict=True):
            if py_dec != native_dec:
                raise AssertionError(
                    f"Native `opa eval` mismatch for {inp}: python={py_dec!r} vs opa={native_dec!r}"
                )

    return {
        "cases_verified": len(inputs),
        "rego_rules_parsed": len(rules),
        "native_opa_verified": native_results is not None,
    }


_INPUT_FIELD_RE = re.compile(r'input\.(\w+)|object\.get\(input, "(\w+)"')


def _check_that_the_matrix_covers(rego: str, inputs: list[dict[str, Any]]) -> None:
    """Fail if a rule reads a field or names a value that no compared input has."""
    compared: dict[str, set[Any]] = {}
    for given in inputs:
        for name, value in given.items():
            compared.setdefault(name, set()).add(value)
    for line in (line.split("#", 1)[0] for line in rego.splitlines()):
        for found in _INPUT_FIELD_RE.finditer(line):
            name = found[1] or found[2]
            values = set(re.findall(r'"([^"]*)"', line)) - ({name} if found[2] else set())
            if name not in compared or not values <= compared[name]:
                raise AssertionError(
                    f"The comparison does not cover this condition: {line.strip()}"
                )


def verify_step_policy_parity(rego_path: Path = STEP_REGO_PATH) -> dict[str, Any]:
    """Compare `plan_step.rego` with `decide_step` for every input, also with the input left out."""
    rego = rego_path.read_text(encoding="utf-8")
    default_decision, rules = parse_policy_gate_rego(rego)
    inputs: list[dict[str, Any]] = []
    expected: list[str] = []
    callers = itertools.product(RiskTier, AuthLevel, (None, "sub_taxpayer_amina_01"))
    yes_or_no = itertools.product((False, True), repeat=5)
    for (tier, auth, sub), (registered, planned, budget, approved, limited) in itertools.product(
        callers, yes_or_no
    ):
        facts = StepFacts(
            tier=tier,
            auth_level=auth,
            subject_ref=sub,
            is_registered=registered,
            is_planned=planned,
            has_budget=budget,
            is_approved=approved,
            rate_limited=limited,
        )
        given = {
            "registry": "MATCH" if registered else None,
            "plan": "NAMED" if planned else None,
            "budget": "LEFT" if budget else None,
            "approval": "GIVEN" if approved else None,
            "subject_ref": sub,
        }
        full = {"tier": tier.value, "auth_level": auth.value, "rate_limited": limited, **given}
        for inp in (full, {name: value for name, value in full.items() if value is not None}):
            decision = evaluate_parsed_rego(default_decision, rules, inp)
            if decision != decide_step(facts):
                raise AssertionError(
                    f"Step policy mismatch for {inp}: python={decide_step(facts)!r} vs rego={decision!r}"
                )
            inputs.append(inp)
            expected.append(decision)
    _check_that_the_matrix_covers(rego, inputs)
    native = _eval_with_native_opa(rego_path, inputs, package="plan_step")
    if native is not None and native != expected:
        raise AssertionError("Native `opa eval` and the parsed step policy differ")
    return {"cases_verified": len(inputs), "rego_rules_parsed": len(rules)}


def main() -> None:
    summary = verify_opa_parity()
    print(f"OPA policy_gate parity verified: {summary}")
    print(f"OPA plan_step parity verified: {verify_step_policy_parity()}")


if __name__ == "__main__":
    main()
