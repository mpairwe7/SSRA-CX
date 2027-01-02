"""Decide whether a skill may make a call, as `ai/policies/capability.rego` does (ADR-067).

The runtime asks before each planned call, and the gateway asks again (`step_gate.py`). The skills stand
in `ai/policies/capabilities.yaml`. A file that breaks one of its rules stops the start of a service.
`tools/verify_opa_policy_parity.py` compares this module with the Rego file.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Mapping, Set
from pathlib import Path
from typing import Annotated, Any, override

import yaml
from pydantic import BaseModel, ConfigDict, Field
from ssra_core import AuthLevel, IntentName, McpErrorCode, RiskTier, SSRAError
from ssra_security import ArgumentSource, DataClass

ROOT = Path(__file__).resolve().parents[4]
TIERS_FILE = Path("ai/policies/risk-tiers.yaml")
SKILLS_FILE = Path("ai/policies/capabilities.yaml")
TOOL_LOCK_FILE = Path("infra/gateway/mcp-tool-hashes.lock.json")
POLICY_FILES = (
    TIERS_FILE,
    SKILLS_FILE,
    Path("ai/policies/policy_gate.rego"),
    Path("ai/policies/plan_step.rego"),
    Path("ai/policies/capability.rego"),
    TOOL_LOCK_FILE,
)
"""Every file that decides what a tool call may do."""

_RANK = {RiskTier.T0: 0, RiskTier.T1: 1, RiskTier.T2: 2, RiskTier.T3: 3}
_WRITING = frozenset({RiskTier.T2, RiskTier.T3})
_CLASS: Mapping[DataClass, int] = {"PUBLIC": 0, "INTERNAL": 1, "CONFIDENTIAL_TAXPAYER": 2}
_TAXPAYERS = frozenset({AuthLevel.T1_TIN_BOUND, AuthLevel.T3_STEP_UP})


class _EachKeyOnce(yaml.SafeLoader):
    """Refuses a key that stands twice. YAML keeps the last value, and a reviewer may see only the first."""

    @override
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[str] = set()
        for key, _ in node.value:
            if (name := str(key.value)) in seen:
                raise ValueError(
                    f"The key '{name}' stands twice, in line {key.start_mark.line + 1}"
                )
            seen.add(name)
        return super().construct_mapping(node, deep)


def read_policy(text: str) -> Any:
    """Read a file that decides, in YAML or JSON, or raise `ValueError` for a key that stands twice."""
    return yaml.load(text, Loader=_EachKeyOnce)  # noqa: S506  # It only adds a rule to the safe one.


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Flow(_Contract):
    """A result of `source` may become an argument of `target`."""

    source: str
    target: str


class Skill(_Contract):
    intents: Annotated[tuple[IntentName, ...], Field(min_length=1)]
    tools: dict[str, Annotated[int, Field(ge=1, le=6)]]
    flows: tuple[Flow, ...] = ()


class _SkillsFile(_Contract):
    version: str
    owner: str
    skills: dict[str, Skill]
    closed: tuple[str, ...]


class SkillFacts(BaseModel):
    """What code knows about a call. The inputs of the policy have the same names and meaning."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    intent: str
    tool: str
    auth_level: AuthLevel
    calls_before: Annotated[int, Field(ge=0)]
    """The calls that this step of the plan has made already."""
    argument_names: tuple[str, ...]
    """The names in the call itself."""
    arguments: tuple[ArgumentSource, ...]
    """What the code that built the call says about them."""


class SkillPolicy:
    """The skills of the assistant, and what each one may do."""

    def __init__(
        self,
        text: str,
        *,
        tool_tiers: Mapping[str, RiskTier],
        intent_tiers: Mapping[str, RiskTier],
        data_classes: Mapping[str, DataClass],
    ) -> None:
        """Read `capabilities.yaml`, or raise `ValueError` for a file that breaks a rule."""
        if "tier" in text.lower():
            raise ValueError(f"{SKILLS_FILE} names a tier. Tiers stand in {TIERS_FILE} only")
        file = _SkillsFile.model_validate(read_policy(text))
        self.skills = file.skills
        self.closed = frozenset(file.closed)
        # T4 has no rank, because no tool may ever serve it.
        self._tool_ranks = {n: _RANK[tier] for n, tier in tool_tiers.items() if tier in _RANK}
        self._intent_ranks = {n: _RANK[tier] for n, tier in intent_tiers.items() if tier in _RANK}
        self._writes = {n for n, tier in tool_tiers.items() if tier in _WRITING}
        self._class_of = {tool: _CLASS[data_class] for tool, data_class in data_classes.items()}
        self._skill_of = {i.value: skill for skill in file.skills.values() for i in skill.intents}
        self._check(file, tools=tool_tiers.keys(), intents=intent_tiers.keys())

    def _check(self, file: _SkillsFile, *, tools: Set[str], intents: Set[str]) -> None:
        served = Counter(i.value for skill in file.skills.values() for i in skill.intents)
        if wrong := sorted(i for i in {*intents, *served} if served[i] != 1):
            raise ValueError(f"These intents have not exactly one skill: {wrong}")
        used = (tool for skill in file.skills.values() for tool in skill.tools)
        places = Counter([*used, *file.closed])
        if wrong := sorted(tool for tool in {*tools, *places} if places[tool] != 1):
            raise ValueError(f"These tools do not stand in exactly one place: {wrong}")
        if unknown := sorted(places.keys() - tools):
            raise ValueError(f"These tools are not registered: {unknown}")
        for name, skill in file.skills.items():
            writes = skill.tools.keys() & self._writes
            if writes and len(skill.tools) > 1:
                raise ValueError(f"The skill {name} changes something, so it may have one tool")
            for flow in skill.flows:
                if not {flow.source, flow.target} <= skill.tools.keys() - writes:
                    raise ValueError(f"The skill {name} has a flow between tools it may not join")

    def is_open(self, tool: str) -> bool:
        """Tell whether any skill may use the tool."""
        return any(tool in skill.tools for skill in self.skills.values())

    def serves(self, tool: str, auth_level: AuthLevel) -> bool:
        """Tell whether the skills use this tool for a caller of this level."""
        rank = self._tool_ranks.get(tool)
        # Everybody may use a public tool. The others serve a taxpayer who is signed in. No skill serves
        # staff: they need skills of their own, with a case and a purpose (OQ-014).
        return rank == 0 or (rank is not None and auth_level in _TAXPAYERS)

    def refusals(self, facts: SkillFacts) -> frozenset[str]:
        """Return the checks that do not hold. The call may pass only if there is none."""
        skill = self._skill_of.get(facts.intent)
        allowed_calls = skill.tools.get(facts.tool, 0) if skill is not None else 0
        tool_rank = self._tool_ranks.get(facts.tool)
        intent_rank = self._intent_ranks.get(facts.intent)
        names = [argument.name for argument in facts.arguments]
        origins = {"person", "code"}
        if skill is not None and facts.tool not in self._writes:
            # A write never gets a value that a tool, a file or a model gave.
            origins |= {f"tool:{f.source}" for f in skill.flows if f.target == facts.tool}
        highest_class = self._class_of.get(facts.tool, -1)
        holds = {
            "ONE_SKILL": skill is not None,
            "TOOL_OF_THE_SKILL": allowed_calls >= 1,
            "CALLS_LEFT": facts.calls_before < allowed_calls,
            "CALLER_OF_THE_SKILL": self.serves(facts.tool, facts.auth_level),
            "TIER_OF_THE_REQUEST": (
                tool_rank is not None and intent_rank is not None and tool_rank <= intent_rank
            ),
            "EACH_ARGUMENT_ONCE": (
                set(names) == set(facts.argument_names)
                and len(set(names)) == len(names) == len(facts.argument_names)
            ),
            "ORIGIN_OF_ARGUMENTS": all(a.origin in origins for a in facts.arguments),
            "CLASS_OF_ARGUMENTS": all(
                _CLASS[a.data_class] <= highest_class for a in facts.arguments
            ),
        }
        return frozenset(name for name, is_true in holds.items() if not is_true)


def load_skill_policy(root: Path = ROOT, policy: type[SkillPolicy] = SkillPolicy) -> SkillPolicy:
    tiers = read_policy((root / TIERS_FILE).read_text(encoding="utf-8"))
    lock = read_policy((root / TOOL_LOCK_FILE).read_text(encoding="utf-8"))
    return policy(
        (root / SKILLS_FILE).read_text(encoding="utf-8"),
        tool_tiers={name: RiskTier(tier) for name, tier in tiers["tool_tiers"].items()},
        intent_tiers={name: RiskTier(tier) for name, tier in tiers["intent_tiers"].items()},
        data_classes={name: tool["data_classification"] for name, tool in lock["tools"].items()},
    )


def policy_version(root: Path = ROOT) -> str:
    """Return one digest over all files that decide. Another one means that other rules hold."""
    digests = [hashlib.sha256((root / name).read_bytes()).hexdigest() for name in POLICY_FILES]
    return hashlib.sha256("\n".join(digests).encode()).hexdigest()


def no_skill_uses(tool: str) -> SSRAError:
    return SSRAError(
        McpErrorCode.NOT_AUTHORIZED, f"No skill may use the tool '{tool}'", status_code=403
    )


def refused_by_skill(refusals: frozenset[str]) -> SSRAError:
    return SSRAError(
        McpErrorCode.NOT_AUTHORIZED,
        f"The skill policy refuses this call: {', '.join(sorted(refusals))}",
        status_code=403,
    )


SKILL_POLICY = load_skill_policy()
