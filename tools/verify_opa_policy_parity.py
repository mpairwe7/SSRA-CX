#!/usr/bin/env python3
"""Compare the three policies with their Python twins, and ask the real engine (Invariant 6).

| Policy | Twin |
| --- | --- |
| `ai/policies/policy_gate.rego` | `ssra_runtime.nodes.policy_gate.evaluate_opa_policy` |
| `ai/policies/plan_step.rego` (ADR-062) | `ssra_runtime.step_policy.decide_step` |
| `ai/policies/capability.rego` (ADR-067) | `ssra_runtime.skill_policy.SkillPolicy` |

The services decide with the twins. The Rego files are the reference that `opa` checks here, and no
service runs `opa`. A small reader in this file understands the first two policies, so a computer
without `opa` still compares them. In CI a missing `opa` is a failure.

It also compares the fields of each tier in `risk-tiers.yaml` with what the policies decide.
"""

from __future__ import annotations

import functools
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, override

from pydantic import ValidationError
from ssra_core import AuthLevel, IntentName, RiskTier
from ssra_runtime.nodes.policy_gate import evaluate_opa_policy
from ssra_runtime.skill_policy import (
    SKILL_POLICY,
    SKILLS_FILE,
    TIERS_FILE,
    TOOL_LOCK_FILE,
    SkillFacts,
    SkillPolicy,
    load_skill_policy,
    read_policy,
)
from ssra_runtime.step_policy import StepFacts, decide_step

ROOT = Path(__file__).resolve().parents[1]
REGO_PATH = ROOT / "ai" / "policies" / "policy_gate.rego"
STEP_REGO_PATH = ROOT / "ai" / "policies" / "plan_step.rego"
SKILL_REGO_PATH = ROOT / "ai" / "policies" / "capability.rego"
SKILL_TEST_PATH = ROOT / "ai" / "policies" / "capability_test.rego"


def _skill_data(root: Path = ROOT) -> tuple[str, ...]:
    return (
        f"capabilities:{root / SKILLS_FILE}",
        f"tiers:{root / TIERS_FILE}",
        f"lock:{root / TOOL_LOCK_FILE}",
    )


_DEFAULT_RE = re.compile(r'^default\s+decision\s*:=\s*"([A-Z_]+)"\s*$')
_RULE_START_RE = re.compile(r'^decision\s*:=\s*"([A-Z_]+)"\s+if\s*\{\s*$')
_EQ_RE = re.compile(r'^input\.([a-z_]+)\s*(==|!=)\s*"([^"]+)"$')
_IN_SET_RE = re.compile(r"^(not\s+)?input\.([a-z_]+)\s+in\s+\{([^}]+)\}$")
# There is no form for `not input.x`, because that also holds when nobody gave x.
_IS_BOOL_RE = re.compile(r"^input\.([a-z_]+)\s*==\s*(true|false)$")
_OBJ_GET_NULL_RE = re.compile(r'^object\.get\(input,\s*"([a-z_]+)",\s*null\)\s*(==|!=)\s*null$')
_OBJ_GET_STR_RE = re.compile(r'^object\.get\(input,\s*"([a-z_]+)",\s*null\)\s*(==|!=)\s*"([^"]+)"$')


@dataclass(frozen=True)
class RegoDecisionRule:
    decision: str
    conditions: tuple[str, ...]


class Case(NamedTuple):
    given: dict[str, Any]
    decision: str
    refusals: frozenset[str] | None = None
    """The checks that the skill policy names, if the input can be read at all."""


# --- A reader for the two policies that decide with plain conditions --------------------------------
def _validate_rego_condition(cond: str) -> None:
    if (
        _EQ_RE.match(cond)
        or _IN_SET_RE.match(cond)
        or _IS_BOOL_RE.match(cond)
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
        members = [item.strip().strip('"') for item in raw_items.split(",") if item.strip()]
        if field not in inp:
            # `opa` reads the field before the `not`, so the rule fails without it, also with `not`.
            return False
        in_set = inp[field] in members
        return (not in_set) if negated else in_set
    if m := _IS_BOOL_RE.match(cond):
        # In Rego 0 is not false, and in Python it is equal to it.
        return inp.get(m.group(1)) is (m.group(2) == "true")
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


_INPUT_FIELD_RE = re.compile(r'input\.(\w+)|object\.get\(input, "(\w+)"')


def _check_that_the_matrix_covers(rego: str, inputs: Sequence[dict[str, Any]]) -> None:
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


# --- The comparison of these two --------------------------------------------------------------------
_WRONG_VALUES = (None, "", "OTHER", 0, 7, ["T0"], {})
# Every text is a good reference, and the policies read an intent only to find a wish for a person.
_ANY_TEXT = frozenset({"subject_ref", "intent"})


def _compare(
    name: str,
    rego_path: Path,
    matrix: Mapping[str, tuple[Any, ...]],
    twin: Callable[[dict[str, Any]], str],
) -> list[Case]:
    """Compare a policy with its twin for each complete input, and try each allowed one broken."""
    rego = rego_path.read_text(encoding="utf-8")
    default_decision, rules = parse_policy_gate_rego(rego)

    def decide(given: dict[str, Any]) -> str:
        return evaluate_parsed_rego(default_decision, rules, given)

    cases: list[Case] = []
    for values in itertools.product(*matrix.values()):
        given = dict(zip(matrix, values, strict=True))
        expected = twin(given)
        without_empty = {field: value for field, value in given.items() if value is not None}
        for inp in (given, without_empty):
            if decide(inp) != expected:
                raise AssertionError(
                    f"{name} mismatch for {inp}: python={expected!r} vs rego={decide(inp)!r}"
                )
            cases.append(Case(inp, expected))
    _check_that_the_matrix_covers(rego, [case.given for case in cases])

    for given in [case.given for case in cases if case.decision == "ALLOW"]:
        for field, valid in matrix.items():
            is_needed = any(twin({**_full(given, matrix), field: v}) != "ALLOW" for v in valid)
            for broken in _broken(given, field):
                is_absent = broken.get(field) is None
                if is_absent and None in valid:
                    continue  # An input that says nothing is complete here, and compared above.
                decision = decide(broken)
                if decision == "ALLOW" and is_needed and (is_absent or field not in _ANY_TEXT):
                    raise AssertionError(f"{name} mismatch: it allows the broken input {broken}")
                cases.append(Case(broken, decision))
    return cases


def _full(given: dict[str, Any], matrix: Mapping[str, tuple[Any, ...]]) -> dict[str, Any]:
    return {field: given.get(field) for field in matrix}


def _broken(given: dict[str, Any], field: str) -> Iterator[dict[str, Any]]:
    yield {name: value for name, value in given.items() if name != field}
    yield from ({**given, field: wrong} for wrong in _WRONG_VALUES)


_TAXPAYER = "sub_taxpayer_amina_01"
_CALLERS: Mapping[str, tuple[Any, ...]] = {
    "tier": tuple(tier.value for tier in RiskTier),
    "auth_level": tuple(level.value for level in AuthLevel),
    "subject_ref": (None, _TAXPAYER),
    "rate_limited": (False, True),
}


def verify_opa_parity(rego_path: Path = REGO_PATH) -> list[Case]:
    """Compare `policy_gate.rego` with `evaluate_opa_policy`."""

    def twin(given: dict[str, Any]) -> str:
        intent = given["intent"]
        return evaluate_opa_policy(
            tier=RiskTier(given["tier"]),
            auth_level=AuthLevel(given["auth_level"]),
            subject_ref=given["subject_ref"],
            intent_name=None if intent is None else IntentName(intent),
            rate_limited=given["rate_limited"],
        )

    intents = (None, IntentName.KNOWLEDGE_QA.value, IntentName.HUMAN_HANDOFF.value)
    return _compare("policy_gate", rego_path, {**_CALLERS, "intent": intents}, twin)


def verify_step_policy_parity(rego_path: Path = STEP_REGO_PATH) -> list[Case]:
    """Compare `plan_step.rego` with `decide_step`."""

    def twin(given: dict[str, Any]) -> str:
        return decide_step(
            StepFacts(
                tier=RiskTier(given["tier"]),
                auth_level=AuthLevel(given["auth_level"]),
                subject_ref=given["subject_ref"],
                is_registered=given["registry"] is not None,
                is_planned=given["plan"] is not None,
                has_budget=given["budget"] is not None,
                is_approved=given["approval"] is not None,
                rate_limited=given["rate_limited"],
            )
        )

    facts = {
        "registry": (None, "MATCH"),
        "plan": (None, "NAMED"),
        "budget": (None, "LEFT"),
        "approval": (None, "GIVEN"),
    }
    return _compare("plan_step", rego_path, {**_CALLERS, **facts}, twin)


# --- The skill policy -------------------------------------------------------------------------------
class _AnyFile(SkillPolicy):
    """Also reads a file that the loader refuses."""

    @override
    def _check(self, *_: Any, **__: Any) -> None:
        pass


def write_other_skill_files(root: Path) -> SkillPolicy:
    """Write files that differ from ours where a rule has nothing to refuse today, and return their twin.

    A flow leads into each of two writes, of T2 and of T3, and one tool gets data of the class INTERNAL.
    """
    skills, tiers, lock = (
        read_policy((ROOT / name).read_text(encoding="utf-8"))
        for name in (SKILLS_FILE, TIERS_FILE, TOOL_LOCK_FILE)
    )
    for skill, target in (
        ("open_case", "cases.create_case"),
        ("book_appointment", "appointments.book_appointment"),
    ):
        flow = {"source": "knowledge.search_knowledge", "target": target}
        skills["skills"][skill]["flows"] = [flow]
    tiers["tool_tiers"]["appointments.book_appointment"] = RiskTier.T3.value
    tiers["intent_tiers"]["book_appointment"] = RiskTier.T3.value
    lock["tools"]["knowledge.search_knowledge"]["data_classification"] = "INTERNAL"
    for name, content in ((SKILLS_FILE, skills), (TIERS_FILE, tiers), (TOOL_LOCK_FILE, lock)):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(json.dumps(content), encoding="utf-8")
    return load_skill_policy(root, _AnyFile)


def _skill_case(given: dict[str, Any], policy: SkillPolicy = SKILL_POLICY) -> Case:
    try:
        facts = SkillFacts.model_validate_json(json.dumps(given))
    except ValidationError:
        return Case(given, "DENY")
    refusals = policy.refusals(facts)
    return Case(given, "DENY" if refusals else "ALLOW", refusals)


_ORIGINS = (
    "person",
    "code",
    "attachment",
    "model",
    "tool:knowledge.search_knowledge",
    "tool:customs.lookup_tariff",
)


_CALL: Mapping[str, Any] = {
    "auth_level": AuthLevel.T1_TIN_BOUND.value,
    "calls_before": 0,
    "argument_names": [],
    "arguments": [],
}


def argument_cases(policy: SkillPolicy = SKILL_POLICY) -> list[Case]:
    """Return each call that a skill may make, with one argument of each origin and class."""
    sources = [
        {"name": "x", "origin": origin, "data_class": data_class}
        for origin, data_class in itertools.product(
            _ORIGINS, ("PUBLIC", "INTERNAL", "CONFIDENTIAL_TAXPAYER")
        )
    ]
    cases: list[Case] = []
    for skill in policy.skills.values():
        for intent, (tool, most), source in itertools.product(
            skill.intents, skill.tools.items(), sources
        ):
            given = {"intent": intent.value, "tool": tool, **_CALL}
            given |= {"argument_names": ["x"], "arguments": [source]}
            cases += [_skill_case({**given, "calls_before": n}, policy) for n in range(most + 2)]
    return cases


@functools.cache
def skill_cases() -> list[Case]:
    """Return inputs for `capability.rego` with the answers of its Python twin."""
    intents = [*(intent.value for intent in IntentName), "another_intent"]
    used = {
        tool: calls for skill in SKILL_POLICY.skills.values() for tool, calls in skill.tools.items()
    }
    tools = [*used, *sorted(SKILL_POLICY.closed), "ledger.another_tool"]
    cases = [
        _skill_case({"intent": intent, "tool": tool, **_CALL, "auth_level": level.value})
        for intent, tool, level in itertools.product(intents, tools, AuthLevel)
    ]
    cases += argument_cases()
    allowed = (
        case.given
        for case in cases
        if case.decision == "ALLOW"
        and case.given["calls_before"] == 0
        and all(source["data_class"] == "PUBLIC" for source in case.given["arguments"])
    )
    return [*cases, *_broken_skill_cases(allowed)]


def _broken_skill_cases(allowed: Iterator[dict[str, Any]]) -> Iterator[Case]:
    """Yield each allowed input with a field that is missing or wrong. None of them may pass."""
    for given in allowed:
        broken: list[dict[str, Any]] = []
        for field in given:
            wrong = (None, "", "0", -1, 0.5, 99, True, {}, [None], [7], ["y"], [[]])
            broken.append({name: value for name, value in given.items() if name != field})
            broken += ({**given, field: bad} for bad in wrong)
        for source in given["arguments"]:
            for field in source:
                less = {name: value for name, value in source.items() if name != field}
                wrong_sources = [{**source, field: bad} for bad in (None, 7, "OTHER", "tool:", [])]
                broken += ({**given, "arguments": [bad]} for bad in (less, *wrong_sources))
            broken += [
                {**given, "arguments": []},
                {**given, "arguments": [source, source]},
                {**given, "argument_names": ["x", "x"]},
                {**given, "argument_names": ["x", "x"], "arguments": [source, source]},
                {**given, "argument_names": ["x", "y"]},
                {**given, "arguments": [source, {**source, "name": "y"}]},
            ]
        for inp in broken:
            case = _skill_case(inp)
            if case.decision == "ALLOW":
                raise AssertionError(f"The twin of capability allows the broken input {inp}")
            yield case


# --- The fields of the tiers ------------------------------------------------------------------------
def verify_tier_fields(tiers_path: Path = ROOT / TIERS_FILE) -> None:
    """Fail if `risk-tiers.yaml` says something else about a tier than both policies decide."""
    stated = read_policy(tiers_path.read_text(encoding="utf-8"))["tiers"]
    if set(stated) != {tier.value for tier in RiskTier}:
        raise AssertionError(f"{tiers_path.name} does not describe the tiers T0 to T4")
    for tier in RiskTier:
        for policy, decided in (
            ("policy_gate", _gate_fields(tier)),
            ("plan_step", _step_fields(tier)),
        ):
            for field, value in decided.items():
                if stated[tier.value].get(field) != value:
                    raise AssertionError(
                        f"{tier.value}: {tiers_path.name} says {field}="
                        f"{stated[tier.value].get(field)!r}, and {policy} decides {value!r}"
                    )


# From the lowest proof of who somebody is to the highest. Staff are no step on this ladder.
_LADDER = (
    AuthLevel.ANONYMOUS,
    AuthLevel.OTP_PHONE,
    AuthLevel.T1_TIN_BOUND,
    AuthLevel.T3_STEP_UP,
)


def _fields(decide: Callable[[AuthLevel, str | None], str]) -> dict[str, Any]:
    """Work out what a tier asks for from the decisions alone."""
    answers = [decide(level, _TAXPAYER) for level in _LADDER]
    if set(answers) == {"HANDOFF"}:
        return {"human_only": True, "requires_auth": False, "requires_step_up": False}
    first = answers.index("ALLOW")
    if set(answers[first:]) != {"ALLOW"}:
        raise AssertionError(f"A higher level than {_LADDER[first]} may do less: {answers}")
    needs_subject = decide(_LADDER[-1], None) != "ALLOW"
    return {
        "human_only": False,
        "requires_auth": needs_subject,
        "min_auth_level": _LADDER[first].value if first else None,
        "requires_step_up": _LADDER[first] == AuthLevel.T3_STEP_UP,
    }


def _gate_fields(tier: RiskTier) -> dict[str, Any]:
    return _fields(
        lambda level, subject: evaluate_opa_policy(
            tier=tier, auth_level=level, subject_ref=subject, intent_name=None, rate_limited=False
        )
    )


def _step_fields(tier: RiskTier) -> dict[str, Any]:
    def decide(level: AuthLevel, subject: str | None, *, is_approved: bool = True) -> str:
        return decide_step(
            StepFacts(
                tier=tier,
                auth_level=level,
                subject_ref=subject,
                is_registered=True,
                is_planned=True,
                has_budget=True,
                is_approved=is_approved,
                rate_limited=False,
            )
        )

    unconfirmed = decide(AuthLevel.T3_STEP_UP, _TAXPAYER, is_approved=False)
    return {**_fields(decide), "requires_confirmation": unconfirmed == "AWAIT_APPROVAL"}


# --- The real engine --------------------------------------------------------------------------------
def _run_opa(opa: str, *arguments: str) -> str:
    done = subprocess.run([opa, *arguments], capture_output=True, text=True, check=False)  # noqa: S603
    if done.returncode:
        raise AssertionError(f"`opa {arguments[0]}` failed:\n{done.stdout}{done.stderr}")
    return done.stdout


def run_the_skill_tests(opa: str, skill_rego: Path = SKILL_REGO_PATH) -> str:
    """Run `capability_test.rego`, and return what it says."""
    return _run_opa(opa, "test", str(skill_rego), str(SKILL_TEST_PATH), *_skill_data()).strip()


def compare_skill_policy(opa: str, skill_rego: Path = SKILL_REGO_PATH) -> int:
    """Compare `capability.rego` with its twin, and return the number of inputs."""
    cases = skill_cases()
    ask_opa(opa, {"capability": cases}, skill_rego=skill_rego)
    with tempfile.TemporaryDirectory() as folder:
        others = argument_cases(write_other_skill_files(Path(folder)))
        ask_opa(opa, {"capability": others}, skill_rego=skill_rego, skill_root=Path(folder))
    return len(cases) + len(others)


def ask_opa(
    opa: str,
    cases: Mapping[str, Sequence[Case]],
    *,
    skill_rego: Path = SKILL_REGO_PATH,
    skill_root: Path = ROOT,
) -> None:
    """Ask the real engine for all cases, in one process, and compare the answers."""
    lists = [
        f'"{name}.{rule}": [d | some c in input.{name}; d := data.ssra.{name}.{rule} with input as c]'
        for name in cases
        for rule in ("decision", *(["refusals"] if name == "capability" else []))
    ]
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as file:
        json.dump({name: [case.given for case in some] for name, some in cases.items()}, file)
        file.flush()
        data = (str(REGO_PATH), str(STEP_REGO_PATH), str(skill_rego), *_skill_data(skill_root))
        flags = itertools.chain.from_iterable(("--data", path) for path in data)
        query = f"{{{', '.join(lists)}}}"
        said = _run_opa(opa, "eval", "--format", "json", "--input", file.name, *flags, query)
    answers = json.loads(said)["result"][0]["expressions"][0]["value"]
    for name, some in cases.items():
        for case, real in zip(some, answers[f"{name}.decision"], strict=True):
            if real != case.decision:
                raise AssertionError(
                    f"The real opa differs on {name} for {case.given}: "
                    f"python={case.decision!r} vs opa={real!r}"
                )
        for case, real in zip(some, answers.get(f"{name}.refusals", []), strict=False):
            if case.refusals is not None and frozenset[str](real) != case.refusals:
                raise AssertionError(
                    f"The real opa differs on {name} for {case.given}: "
                    f"python={sorted(case.refusals)} vs opa={sorted(real)}"
                )


def main() -> None:
    cases = {
        "policy_gate": verify_opa_parity(),
        "plan_step": verify_step_policy_parity(),
    }
    verify_tier_fields()
    for name, some in cases.items():
        print(f"{name}.rego and its Python twin agree on {len(some)} inputs")
    print("risk-tiers.yaml says about each tier what both policies decide")

    opa = shutil.which("opa")
    if opa is None:
        missing = "`opa` is not on the PATH. The workflow `ci.yml` and `.gitlab-ci.yml` name the version and its SHA-256."
        if os.environ.get("CI"):
            sys.exit(f"{missing} CI does not pass without the real engine.")
        print(f"NOT CHECKED with the real engine, and capability.rego not at all: {missing}")
        return
    policies = (str(REGO_PATH), str(STEP_REGO_PATH), str(SKILL_REGO_PATH), str(SKILL_TEST_PATH))
    _run_opa(opa, "check", "--strict", *policies)
    tests = run_the_skill_tests(opa)
    ask_opa(opa, cases)
    version = _run_opa(opa, "version").splitlines()[0]
    total = sum(map(len, cases.values())) + compare_skill_policy(opa)
    print(f"opa ({version}) agrees on all {total} inputs of policy_gate, plan_step and capability")
    print(f"opa check --strict passes, and opa test says {tests}")


if __name__ == "__main__":
    main()
