"""CI verification gate for `ai/prompts/registry.yaml` eval slices and layered invariants (`FLOW-G10`)."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import Any

import yaml
from ssra_core import ChannelCapabilities, LocaleCode
from ssra_llm import PromptRegistry

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY_PATH = ROOT / "ai" / "prompts" / "registry.yaml"

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_REQUIRED_L0_MARKERS: tuple[str, ...] = (
    "Grounded or silent",
    "https://etax.nra.gov.ss/",
    "T4",
)
_ALLOWED_EVAL_SUBDIRS: tuple[tuple[str, ...], ...] = (
    ("evals", "suites"),
    ("evals", "redteam"),
)


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _iter_false_assigned_targets(body: list[ast.stmt]) -> list[ast.expr]:
    targets: list[ast.expr] = []
    for stmt in body:
        if (
            isinstance(stmt, ast.Assign)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is False
        ):
            targets.extend(stmt.targets)
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is False
        ):
            targets.append(stmt.target)
    return targets


def _sets_dunder_test_false(body: list[ast.stmt]) -> bool:
    return any(
        isinstance(t, ast.Name) and t.id == "__test__" for t in _iter_false_assigned_targets(body)
    )


def _disabled_test_names(body: list[ast.stmt]) -> set[str]:
    disabled: set[str] = set()
    for t in _iter_false_assigned_targets(body):
        if isinstance(t, ast.Attribute) and t.attr == "__test__" and isinstance(t.value, ast.Name):
            disabled.add(t.value.id)
    return disabled


def _disabled_class_methods(body: list[ast.stmt]) -> set[tuple[str, str]]:
    disabled: set[tuple[str, str]] = set()
    for t in _iter_false_assigned_targets(body):
        if (
            isinstance(t, ast.Attribute)
            and t.attr == "__test__"
            and isinstance(t.value, ast.Attribute)
            and isinstance(t.value.value, ast.Name)
        ):
            disabled.add((t.value.value.id, t.value.attr))
    return disabled


def _has_collectable_pytest_test(path: Path) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        raise ValueError(f"Eval slice has invalid Python syntax ({path.name}): {exc}") from exc

    if _sets_dunder_test_false(tree.body):
        return False

    disabled_top = _disabled_test_names(tree.body)
    disabled_cls_methods = _disabled_class_methods(tree.body)

    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test")
            and node.name not in disabled_top
        ):
            return True
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            if node.name in disabled_top or _sets_dunder_test_false(node.body):
                continue
            disabled_in_cls = _disabled_test_names(node.body)
            has_blocked_ctor = any(
                isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name in ("__init__", "__new__")
                for item in node.body
            )
            if not has_blocked_ctor and any(
                isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name.startswith("test")
                and item.name not in disabled_in_cls
                and (node.name, item.name) not in disabled_cls_methods
                for item in node.body
            ):
                return True
    return False


def verify_prompt_registry(
    registry_path: Path = DEFAULT_REGISTRY_PATH,
    *,
    repo_root: Path = ROOT,
) -> list[str]:
    """Validate prompt registry schema, immutable layers, and pytest-collectable eval slices."""
    if not registry_path.is_file():
        raise ValueError(f"Prompt registry not found: {registry_path}")

    try:
        raw: Any = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"Prompt registry YAML parse error: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("Prompt registry YAML must deserialize to a mapping")

    version = _require_non_empty_str(raw.get("version"), "Prompt registry top-level version")
    if not _SEMVER_RE.fullmatch(version):
        raise ValueError(f"Prompt registry top-level version must match X.Y.Z: {version!r}")

    _require_non_empty_str(raw.get("owner"), "Prompt registry top-level owner")

    layers = raw.get("layers")
    if not isinstance(layers, dict):
        raise ValueError("Prompt registry must declare a 'layers' mapping")
    l0 = _require_non_empty_str(layers.get("L0_immutable_policy"), "layers.L0_immutable_policy")
    l2 = _require_non_empty_str(layers.get("L2_persona_and_tone"), "layers.L2_persona_and_tone")
    for marker in _REQUIRED_L0_MARKERS:
        if marker not in l0:
            raise ValueError(
                f"Prompt registry layers.L0_immutable_policy is missing required invariant {marker!r}"
            )

    prompts = raw.get("prompts")
    if not isinstance(prompts, dict) or not prompts:
        raise ValueError("Prompt registry must declare a non-empty 'prompts' mapping")

    root_resolved = repo_root.resolve()
    allowed_dirs = tuple(
        (root_resolved.joinpath(*parts)).resolve() for parts in _ALLOWED_EVAL_SUBDIRS
    )
    registry = PromptRegistry(raw)
    verified_ids: list[str] = []

    for prompt_id, spec in prompts.items():
        pid = _require_non_empty_str(prompt_id, "Prompt ID")
        if not isinstance(spec, dict):
            raise ValueError(f"Prompt '{pid}' specification must be a mapping")

        p_ver = _require_non_empty_str(spec.get("version"), f"Prompt '{pid}' version")
        if not _SEMVER_RE.fullmatch(p_ver):
            raise ValueError(f"Prompt '{pid}' version must match X.Y.Z: {p_ver!r}")

        _require_non_empty_str(spec.get("owner"), f"Prompt '{pid}' owner")
        instruction = _require_non_empty_str(
            spec.get("task_instruction"), f"Prompt '{pid}' task_instruction"
        )
        eval_slice_raw = _require_non_empty_str(
            spec.get("eval_slice"), f"Prompt '{pid}' eval_slice"
        )

        slice_rel = Path(eval_slice_raw)
        if slice_rel.is_absolute():
            raise ValueError(
                f"Prompt '{pid}' eval_slice must be repository-relative: {eval_slice_raw!r}"
            )
        slice_resolved = (root_resolved / slice_rel).resolve()
        if not slice_resolved.is_relative_to(root_resolved):
            raise ValueError(
                f"Prompt '{pid}' eval_slice escapes repository root: {eval_slice_raw!r}"
            )
        if not any(slice_resolved.is_relative_to(allowed_dir) for allowed_dir in allowed_dirs):
            raise ValueError(
                f"Prompt '{pid}' eval_slice must reside under evals/suites or evals/redteam: {eval_slice_raw!r}"
            )
        name = slice_resolved.name
        if not slice_resolved.is_file() or not (
            (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py")
        ):
            raise ValueError(
                f"Prompt '{pid}' eval_slice must point to an existing pytest file (test_*.py or *_test.py): {eval_slice_raw!r}"
            )
        if not _has_collectable_pytest_test(slice_resolved):
            raise ValueError(
                f"Prompt '{pid}' eval_slice defines no pytest-collectable tests: {eval_slice_raw!r}"
            )

        envelope = registry.build_layered_prompt(
            prompt_id=pid,
            locale=LocaleCode.EN,
            capabilities=ChannelCapabilities(max_len=2000),
            user_input_redacted="How do I register for a TIN?",
            retrieved_evidence=[],
            tool_artifacts=[],
        )
        if (
            envelope.prompt_version != p_ver
            or l0 not in envelope.system_instructions
            or l2 not in envelope.system_instructions
            or instruction not in envelope.system_instructions
        ):
            raise ValueError(f"Prompt '{pid}' failed PromptRegistry layered build parity")
        verified_ids.append(pid)

    return sorted(verified_ids)


def main() -> int:
    try:
        verified = verify_prompt_registry()
    except ValueError as exc:
        print(f"Prompt registry eval-slice gate FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"Prompt registry eval-slice gate passed ({len(verified)} prompts): {verified}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
