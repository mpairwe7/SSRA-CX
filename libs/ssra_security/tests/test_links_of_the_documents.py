"""A link in the documents leads to a file, and to a heading when it names one."""

from __future__ import annotations

import re
import subprocess
from functools import cache
from itertools import count
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
# `](page.md)` or `](page.md "title")`, and a line `[name]: page.md`.
_LINK = re.compile(r"(?:\]\(|^ {0,3}\[[^\]]+\]: +)([^)\s]+)(?=[)\s]|$)", re.MULTILINE)


def _without_code(text: str) -> str:
    return re.sub(r"`[^`\n]*`", "", re.sub(r"```.*?```", "", text, flags=re.DOTALL))


@cache
def _headings(file: Path) -> frozenset[str]:
    """Return the names that GitHub gives to the headings of a file."""
    names: list[str] = []
    text = re.sub(r"```.*?```", "", file.read_text(encoding="utf-8"), flags=re.DOTALL)
    for heading in re.findall(r"^#{1,6} +(.+?) *$", text, re.MULTILINE):
        shown = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).lower()
        name = re.sub(r"[^\w\- ]", "", shown).replace(" ", "-")
        repeated = (f"{name}-{number}" for number in count(1))
        names.append(name if name not in names else next(n for n in repeated if n not in names))
    return frozenset(names)


def _broken(file: Path, text: str) -> list[str]:
    broken: list[str] = []
    for link in _LINK.findall(_without_code(text)):
        if re.match(r"[a-z]+:", link):
            continue
        path, _, heading = link.partition("#")
        target = (file.parent / path).resolve() if path else file
        if not target.exists() or (
            heading and target.suffix == ".md" and heading not in _headings(target)
        ):
            broken.append(link)
    return broken


def test_every_link_of_the_documents_leads_somewhere() -> None:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "*.md"],  # noqa: S607
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split("\0")  # fmt: skip
    files = [ROOT / name for name in listed if name and (ROOT / name).exists()]
    assert len(files) > 50
    found = {str(f.relative_to(ROOT)): _broken(f, f.read_text(encoding="utf-8")) for f in files}
    assert {name: links for name, links in found.items() if links} == {}


def test_a_broken_link_is_found() -> None:
    page = ROOT / "docs" / "runbooks" / "README.md"
    good = '[a](./configuration.md "title") [b](https://example.com/#x) `[c](./none.md)`'
    assert _broken(page, good) == []
    bad = '[a](./configuration.md#no-such-heading) [b](./none.md "title") [c][d]\n\n[d]: #nor-this'
    assert _broken(page, bad) == ["./configuration.md#no-such-heading", "./none.md", "#nor-this"]


def test_repeated_headings_get_numbers_as_on_github(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text("# Foo-1\n# Foo\n# Foo\n## `a_b`: [x](y)!\n", encoding="utf-8")
    assert _headings(page) == {"foo-1", "foo", "foo-2", "a_b-x"}
