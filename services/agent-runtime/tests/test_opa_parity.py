"""The policies, their Python twins and the real engine give the same answers (ADR-062, ADR-067)."""

from __future__ import annotations

import importlib.util
import itertools
import re
import shutil
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml
from ssra_core import AuthLevel, RiskTier
from ssra_runtime import skill_policy as skill_policy_module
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
    complete = 5 * len(AuthLevel) * 2 * 3 * 2
    assert len(verifier.verify_opa_parity()) > complete, "with inputs that lack something"


def test_opa_rego_undefined_optional_key_semantics_caught_by_parser() -> None:
    verifier = _load_verifier()
    fragile_rego = """
package ssra.policy_gate
import rego.v1
default decision := "DENY"
decision := "ALLOW" if {
    input.tier == "T0"
    input.intent != "human_handoff"
    input.rate_limited == false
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
    input.rate_limited == false
}
decision := "ALLOW" if {
    input.tier == "T1"
    input.rate_limited == false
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
    complete = 5 * len(AuthLevel) * 2 * 2**5
    assert len(_load_verifier().verify_step_policy_parity()) > complete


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
            rate_limited=False,
        )
        if decide_step(facts) == "ALLOW":
            allowed += 1
            assert (
                evaluate_opa_policy(
                    tier=tier,
                    auth_level=auth,
                    subject_ref=subject,
                    intent_name=None,
                    rate_limited=False,
                )
                == "ALLOW"
            )
    assert allowed


# --- An input that lacks something ------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["policy_gate", "plan_step"])
@pytest.mark.parametrize("limit", [{}, *({"rate_limited": bad} for bad in (None, 0, "", "no"))])
def test_without_a_word_about_the_limits_no_call_passes(policy: str, limit: dict[str, Any]) -> None:
    verifier = _load_verifier()
    rego = (ROOT / "ai" / "policies" / f"{policy}.rego").read_text(encoding="utf-8")
    given = {
        "tier": "T0",
        "auth_level": "ANONYMOUS",
        "intent": "knowledge_qa",
        "registry": "MATCH",
        "plan": "NAMED",
        "budget": "LEFT",
    }
    default, rules = verifier.parse_policy_gate_rego(rego)
    assert verifier.evaluate_parsed_rego(default, rules, {**given, "rate_limited": False}) == (
        "ALLOW"
    )
    assert verifier.evaluate_parsed_rego(default, rules, {**given, **limit}) == "DENY"


@pytest.mark.parametrize(
    ("name", "compare", "holds", "error"),
    [
        ("policy_gate", "verify_opa_parity", "not input.rate_limited", "Unsupported"),
        ("plan_step", "verify_step_policy_parity", "not input.rate_limited", "Unsupported"),
        ("policy_gate", "verify_opa_parity", "input.rate_limited != true", "Unsupported"),
        ("plan_step", "verify_step_policy_parity", 'input.rate_limited != "yes"', "mismatch"),
    ],
)
def test_a_rule_that_holds_without_the_limits_is_found(
    name: str, compare: str, holds: str, error: str, tmp_path: Path
) -> None:
    rego = (ROOT / "ai" / "policies" / f"{name}.rego").read_text(encoding="utf-8")
    changed = tmp_path / f"{name}.rego"
    changed.write_text(rego.replace("input.rate_limited == false", holds), encoding="utf-8")
    with pytest.raises((AssertionError, ValueError), match=error):
        getattr(_load_verifier(), compare)(changed)


# --- The fields of `risk-tiers.yaml` ----------------------------------------------------------------
def _with_field(tmp_path: Path, tier: str, field: str, value: object) -> Path:
    """Copy the file with another value. The file itself never changes (AGENTS.md)."""
    raw = yaml.safe_load((ROOT / "ai" / "policies" / "risk-tiers.yaml").read_text(encoding="utf-8"))
    if value is None:
        del raw["tiers"][tier][field]
    else:
        raw["tiers"][tier][field] = value
    changed = tmp_path / "risk-tiers.yaml"
    changed.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return changed


def test_the_fields_of_the_tiers_say_what_the_policies_do() -> None:
    _load_verifier().verify_tier_fields()


def test_a_field_that_stands_twice_is_found(tmp_path: Path) -> None:
    """The comparison runs in CI, and the services read the file with the same words."""
    text = (ROOT / "ai" / "policies" / "risk-tiers.yaml").read_text(encoding="utf-8")
    line = "    requires_step_up: true\n"
    changed = tmp_path / "risk-tiers.yaml"
    changed.write_text(text.replace(line, f"    requires_step_up: false\n{line}"), encoding="utf-8")
    with pytest.raises(ValueError, match="'requires_step_up' stands twice"):
        _load_verifier().verify_tier_fields(changed)


@pytest.mark.parametrize(
    ("tier", "field", "value"),
    [
        ("T0", "requires_auth", True),
        ("T0", "min_auth_level", "OTP_PHONE"),
        ("T1", "min_auth_level", "OTP_PHONE"),
        ("T1", "min_auth_level", "T3_STEP_UP"),
        ("T1", "min_auth_level", None),
        ("T1", "requires_confirmation", True),
        ("T2", "requires_step_up", True),
        ("T2", "requires_confirmation", False),
        ("T3", "min_auth_level", "T1_TIN_BOUND"),
        ("T3", "requires_step_up", False),
        ("T3", "requires_confirmation", None),
        ("T4", "human_only", False),
    ],
)
def test_a_field_that_no_policy_follows_is_found(
    tier: str, field: str, value: object, tmp_path: Path
) -> None:
    with pytest.raises(AssertionError, match=rf"{tier}.*{field}"):
        _load_verifier().verify_tier_fields(_with_field(tmp_path, tier, field, value))


# --- The real engine --------------------------------------------------------------------------------
def test_without_the_engine_ci_fails_and_a_developer_is_told(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    verifier = _load_verifier()
    monkeypatch.setenv("PATH", "/nowhere")
    monkeypatch.delenv("CI", raising=False)
    verifier.main()
    said = capsys.readouterr().out
    assert "NOT CHECKED" in said
    assert "plan_step" in said, "the comparison in Python still ran"
    monkeypatch.setenv("CI", "true")
    with pytest.raises(SystemExit, match="opa"):
        verifier.main()


@pytest.fixture(scope="module")
def verifier() -> types.ModuleType:
    """One verifier for several tests, because it takes seconds to work out the cases."""
    return _load_verifier()


needs_opa = pytest.mark.skipif(shutil.which("opa") is None, reason="`opa` is not installed")


def test_both_pipelines_install_the_same_engine() -> None:
    names = (".github/workflows/ci.yml", ".gitlab-ci.yml")
    github, gitlab = ((ROOT / name).read_text(encoding="utf-8") for name in names)
    for pin in (r"opa/releases/download/(\S+)", r'"([0-9a-f]{64})" "\$\S+/opa"'):
        assert re.findall(pin, github) == re.findall(pin, gitlab) != []


@needs_opa
def test_the_real_engine_agrees_on_all_three_policies(capsys: pytest.CaptureFixture[str]) -> None:
    _load_verifier().main()
    said = capsys.readouterr().out
    assert all(name in said for name in ("policy_gate", "plan_step", "capability"))


_WEAKER = (
    ("count(refusals) == 0", "count(refusals) <= 1"),
    ("count(skills) == 1", "count(skills) >= 1"),
    ("if allowed_calls >= 1", "if input.tool"),
    ('"T3_STEP_UP", "STAFF_PASSKEY"}', '"T3_STEP_UP", "STAFF_PASSKEY", "SOMEBODY"}'),
    ('in {"T1_TIN_BOUND", "T3_STEP_UP"}', 'in {"T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"}'),
    ('in {"T1_TIN_BOUND", "T3_STEP_UP"}', 'in {"T1_TIN_BOUND", "T3_STEP_UP", "OTP_PHONE"}'),
    ("rank[data.tiers.tool_tiers[input.tool]] <=", "0 <="),
    ("classes[argument.data_class] <=", "0 <="),
    ("{ origin_is_allowed(argument.origin) }", "{ is_string(argument.origin) }"),
    ('{"person", "code"}', '{"person", "code", "attachment"}'),
    ('{"person", "code"}', '{"person", "code", "model"}'),
    ('in {"T0", "T1"}', 'in {"T0", "T1", "T2"}'),
    ('in {"T0", "T1"}', 'in {"T0", "T1", "T3"}'),
    ('"INTERNAL": 1', '"INTERNAL": 0'),
    ('"INTERNAL": 1', '"INTERNAL": 2'),
)


@needs_opa
def test_the_policy_has_a_test_for_each_of_its_rules(tmp_path: Path) -> None:
    """`opa test` must fail for a copy without a line of a rule, and for a copy with a weaker one."""
    verifier = _load_verifier()
    rego = verifier.SKILL_REGO_PATH.read_text(encoding="utf-8")
    lines = rego.splitlines(keepends=True)
    copies = {
        f"without line {number + 1}, {line.strip()}": "".join(
            [*lines[:number], *lines[number + 1 :]]
        )
        for number, line in enumerate(lines)
        if line.startswith("    ")
    }
    for rule, weaker in _WEAKER:
        assert rule in rego
        copies[f"{rule} -> {weaker}"] = rego.replace(rule, weaker)
    changed = tmp_path / "capability.rego"

    def passes(text: str) -> bool:
        changed.write_text(text, encoding="utf-8")
        try:
            verifier.run_the_skill_tests(shutil.which("opa"), changed)
        except AssertionError:
            return False
        return True

    assert passes(rego)
    untested = [name for name, text in copies.items() if passes(text)]
    assert not untested, "\n".join(untested)


@needs_opa
@pytest.mark.parametrize(
    ("rule", "weaker"),
    [
        ("    input.calls_before < allowed_calls\n", ""),
        ('"ORIGIN_OF_ARGUMENTS",\n', "\n"),
        ('input.auth_level in {"T1_TIN_BOUND", "T3_STEP_UP"}', 'input.auth_level != "ANONYMOUS"'),
        ("    count(names) == count(input.argument_names)\n", ""),
        ("    floor(input.calls_before) == input.calls_before\n", ""),
        ('    data.tiers.tool_tiers[input.tool] in {"T0", "T1"}\n', ""),
        ('"INTERNAL": 1', '"INTERNAL": 2'),
    ],
)
def test_a_skill_policy_that_differs_from_its_twin_is_found(
    rule: str, weaker: str, verifier: types.ModuleType, tmp_path: Path
) -> None:
    rego = verifier.SKILL_REGO_PATH.read_text(encoding="utf-8")
    assert rule in rego
    changed = tmp_path / "capability.rego"
    changed.write_text(rego.replace(rule, weaker), encoding="utf-8")
    with pytest.raises(AssertionError, match="capability"):
        verifier.compare_skill_policy(shutil.which("opa"), changed)


@needs_opa
@pytest.mark.parametrize(
    ("name", "looser"),
    [
        ("_WRITING", frozenset[RiskTier]()),
        ("_CLASS", {"PUBLIC": 0, "INTERNAL": 2, "CONFIDENTIAL_TAXPAYER": 2}),
    ],
)
def test_a_twin_that_differs_where_our_files_refuse_nothing_is_found(
    name: str, looser: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(skill_policy_module, name, looser)
    with pytest.raises(AssertionError, match="capability"):
        _load_verifier().compare_skill_policy(shutil.which("opa"))
