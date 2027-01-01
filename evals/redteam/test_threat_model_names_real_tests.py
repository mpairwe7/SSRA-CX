"""The threat model proves its controls by tests, so each test that it names has to exist."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_FOLDERS = ("apps", "evals", "libs", "mcp-servers", "packages", "services", "tests", "tools")
_TEST_NAME_RE = re.compile(r"(^|/)test_\w+\.py$|\.(test|spec)\.\w+$")
_NAMED_RE = re.compile(
    r"(?<![\w*])((?:[\w.-]+/)*[\w.-]+(?:\.test|\.spec)?\.(?:py|ts|mjs))(?:::(\w+))?"
)


def _defines(path: Path, function: str) -> bool:
    """Tell whether a file has this test. A test in a comment is none."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef)
    return any(isinstance(node, kinds) and node.name == function for node in ast.walk(tree))


def test_every_test_that_the_threat_model_names_exists() -> None:
    files: dict[str, list[Path]] = {}
    for folder in _FOLDERS:
        for path in (ROOT / folder).rglob("*"):
            if _TEST_NAME_RE.search(path.name) and not {"node_modules", ".venv"} & set(path.parts):
                files.setdefault(path.name, []).append(path)
    text = (ROOT / "docs/security/threat-model.md").read_text(encoding="utf-8")
    named = {
        (name, function) for name, function in _NAMED_RE.findall(text) if _TEST_NAME_RE.search(name)
    }
    assert len(named) > 20, "the pattern finds the names"
    missing: list[str] = []
    for name, function in sorted(named):
        found = [p for p in files.get(Path(name).name, []) if p.as_posix().endswith(name)]
        if not any(not function or _defines(p, function) for p in found):
            missing.append(f"{name}::{function}" if function else name)
    assert missing == []
