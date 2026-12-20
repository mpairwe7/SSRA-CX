"""Tests for the prompt registry eval-slice CI gate (`FLOW-G10`)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _load_gate_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "verify_prompt_registry_eval_slices",
        ROOT / "tools" / "verify_prompt_registry_eval_slices.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _valid_registry_payload() -> dict[str, Any]:
    return {
        "version": "2026.12.1",
        "owner": "SSRA AI Governance",
        "layers": {
            "L0_immutable_policy": (
                "Grounded or silent. Use https://etax.nra.gov.ss/. Tier T4 is human-only."
            ),
            "L2_persona_and_tone": "Clear, respectful, multilingual guidance.",
        },
        "prompts": {
            "compose_v1": {
                "version": "1.0.0",
                "owner": "ssra-runtime-team",
                "eval_slice": "evals/suites/test_sample.py",
                "task_instruction": "Compose a grounded answer.",
            }
        },
    }


def test_repo_prompt_registry_passes_eval_slice_gate() -> None:
    mod = _load_gate_module()
    verified = mod.verify_prompt_registry(ROOT / "ai" / "prompts" / "registry.yaml", repo_root=ROOT)
    assert verified == ["compose_knowledge_v1", "compose_v1", "understand_v1"]
    assert mod.main() == 0


def test_prompt_registry_gate_rejects_broken_or_uncollectable_eval_slices(tmp_path: Path) -> None:
    mod = _load_gate_module()
    slice_path = tmp_path / "evals" / "suites" / "test_sample.py"
    slice_path.parent.mkdir(parents=True, exist_ok=True)
    slice_path.write_text("def test_ok() -> None:\n    assert True\n", encoding="utf-8")

    class_slice = tmp_path / "evals" / "redteam" / "sample_test.py"
    class_slice.parent.mkdir(parents=True, exist_ok=True)
    class_slice.write_text(
        "class TestSample:\n    def testredteam(self) -> None:\n        assert True\n",
        encoding="utf-8",
    )
    prefix_fn_slice = tmp_path / "evals" / "suites" / "test_prefix.py"
    prefix_fn_slice.write_text("def testexample() -> None:\n    assert True\n", encoding="utf-8")

    reg_path = tmp_path / "registry.yaml"
    reg_path.write_text(yaml.safe_dump(_valid_registry_payload()), encoding="utf-8")
    assert mod.verify_prompt_registry(reg_path, repo_root=tmp_path) == ["compose_v1"]

    for ok_slice in ("evals/redteam/sample_test.py", "evals/suites/test_prefix.py"):
        payload = _valid_registry_payload()
        payload["prompts"]["compose_v1"]["eval_slice"] = ok_slice
        reg_path.write_text(yaml.safe_dump(payload), encoding="utf-8")
        assert mod.verify_prompt_registry(reg_path, repo_root=tmp_path) == ["compose_v1"]

    with pytest.raises(ValueError, match="not found"):
        mod.verify_prompt_registry(tmp_path / "missing.yaml", repo_root=tmp_path)

    reg_path.write_text(":::bad yaml: [", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML parse error"):
        mod.verify_prompt_registry(reg_path, repo_root=tmp_path)

    reg_path.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        mod.verify_prompt_registry(reg_path, repo_root=tmp_path)

    bad_cases: list[tuple[str, dict[str, Any]]] = [
        ("X.Y.Z", {**_valid_registry_payload(), "version": "2026-12"}),
        ("top-level owner", {**_valid_registry_payload(), "owner": ""}),
        ("top-level owner", {**_valid_registry_payload(), "owner": True}),
        ("'layers' mapping", {**_valid_registry_payload(), "layers": []}),
        (
            "L0_immutable_policy",
            {
                **_valid_registry_payload(),
                "layers": {"L0_immutable_policy": "", "L2_persona_and_tone": "ok"},
            },
        ),
        (
            "L2_persona_and_tone",
            {
                **_valid_registry_payload(),
                "layers": {
                    "L0_immutable_policy": "Grounded or silent https://etax.nra.gov.ss/ T4",
                    "L2_persona_and_tone": "",
                },
            },
        ),
        (
            "missing required invariant",
            {
                **_valid_registry_payload(),
                "layers": {
                    "L0_immutable_policy": "Be helpful without policy anchors.",
                    "L2_persona_and_tone": "ok",
                },
            },
        ),
        ("'prompts' mapping", {**_valid_registry_payload(), "prompts": {}}),
    ]
    for pattern, payload in bad_cases:
        reg_path.write_text(yaml.safe_dump(payload), encoding="utf-8")
        with pytest.raises(ValueError, match=pattern):
            mod.verify_prompt_registry(reg_path, repo_root=tmp_path)

    nested_only = tmp_path / "evals" / "suites" / "test_nested_only.py"
    nested_only.write_text(
        "def helper() -> None:\n    def test_hidden() -> None:\n        pass\n", encoding="utf-8"
    )
    non_test_name = tmp_path / "evals" / "suites" / "helper_only.py"
    non_test_name.write_text("def test_ok() -> None:\n    assert True\n", encoding="utf-8")
    outside_evals = tmp_path / "tools" / "test_outside.py"
    outside_evals.parent.mkdir(parents=True, exist_ok=True)
    outside_evals.write_text("def test_ok() -> None:\n    assert True\n", encoding="utf-8")
    broken_syntax = tmp_path / "evals" / "suites" / "test_broken_syntax.py"
    broken_syntax.write_text("def test_broken(:\n", encoding="utf-8")
    mod_disabled = tmp_path / "evals" / "suites" / "test_mod_disabled.py"
    mod_disabled.write_text(
        "__test__ = False\ndef test_ok() -> None:\n    assert True\n", encoding="utf-8"
    )
    cls_disabled = tmp_path / "evals" / "suites" / "test_cls_disabled.py"
    cls_disabled.write_text(
        "class TestDisabled:\n    __test__: bool = False\n    def test_ok(self) -> None:\n        assert True\n",
        encoding="utf-8",
    )
    cls_custom_new = tmp_path / "evals" / "suites" / "test_cls_new.py"
    cls_custom_new.write_text(
        "class TestNew:\n    def __new__(cls): return super().__new__(cls)\n    def test_ok(self) -> None:\n        assert True\n",
        encoding="utf-8",
    )
    fn_disabled = tmp_path / "evals" / "suites" / "test_fn_disabled.py"
    fn_disabled.write_text(
        "def test_ok() -> None:\n    assert True\ntest_ok.__test__ = False\n",
        encoding="utf-8",
    )
    method_disabled = tmp_path / "evals" / "suites" / "test_method_disabled.py"
    method_disabled.write_text(
        "class TestMethodDisabled:\n    def test_a(self) -> None:\n        assert True\n    test_a.__test__ = False\n    def test_b(self) -> None:\n        assert True\nTestMethodDisabled.test_b.__test__ = False\n",
        encoding="utf-8",
    )

    prompt_bad_cases: list[tuple[str, dict[str, Any]]] = [
        ("X.Y.Z", {"version": "v1"}),
        ("owner", {"owner": ""}),
        ("task_instruction", {"task_instruction": ["not-a-str"]}),
        ("eval_slice", {"eval_slice": ""}),
        ("repository-relative", {"eval_slice": "/etc/passwd"}),
        ("escapes repository root", {"eval_slice": "../../outside.py"}),
        ("evals/suites or evals/redteam", {"eval_slice": "tools/test_outside.py"}),
        ("existing pytest file", {"eval_slice": "evals/suites/missing.py"}),
        ("existing pytest file", {"eval_slice": "evals/suites/helper_only.py"}),
        ("pytest-collectable tests", {"eval_slice": "evals/suites/test_nested_only.py"}),
        ("pytest-collectable tests", {"eval_slice": "evals/suites/test_mod_disabled.py"}),
        ("pytest-collectable tests", {"eval_slice": "evals/suites/test_cls_disabled.py"}),
        ("pytest-collectable tests", {"eval_slice": "evals/suites/test_cls_new.py"}),
        ("pytest-collectable tests", {"eval_slice": "evals/suites/test_fn_disabled.py"}),
        ("pytest-collectable tests", {"eval_slice": "evals/suites/test_method_disabled.py"}),
        ("invalid Python syntax", {"eval_slice": "evals/suites/test_broken_syntax.py"}),
    ]
    for pattern, override in prompt_bad_cases:
        data = _valid_registry_payload()
        data["prompts"]["compose_v1"].update(override)
        reg_path.write_text(yaml.safe_dump(data), encoding="utf-8")
        with pytest.raises(ValueError, match=pattern):
            mod.verify_prompt_registry(reg_path, repo_root=tmp_path)
