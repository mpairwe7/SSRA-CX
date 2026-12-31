"""Write every Arabic and Juba Arabic text that people read into one sheet for a native speaker.

Nobody has reviewed these texts (OQ-008). The sheet is a CSV file that a spreadsheet program opens.
Each row says where the text lives, so that a correction can be applied there. It is made from the
code each time and is not stored in the repository.

Usage: SSRA_RUNTIME_MODE=reference uv run python tools/build_language_review_sheet.py OUT.csv
"""

from __future__ import annotations

import ast
import csv
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import yaml
from ssra_adapters import MockOfficialChannelsAdapter
from ssra_core import LocaleCode
from ssra_runtime.safety_replies import UNVERIFIED_CONTACT, SafetyReply, safety_reply

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "services" / "agent-runtime" / "src" / "ssra_runtime"
LANGUAGES = {LocaleCode.AR: "Arabic", LocaleCode.PGA: "Juba Arabic"}
_ARABIC_WORD_RE = re.compile(r"[\u0600-\u06ff]+")
_JUBA_TEST_RE = re.compile(r"LocaleCode\.PGA|'pga'")
_PATTERN_RE = re.compile(r"\(\?|\\[wsb]|\|")
_WEB_TEXTS_RE = re.compile(
    r"const (LOCALE_UI_STRINGS|DOC_LABELS) = (\{.*?\n      \});", flags=re.DOTALL
)


class Row(NamedTuple):
    language: str
    kind: str
    where: str
    english: str
    text: str
    ok: str = ""
    better_wording: str = ""


def _safety_replies() -> Iterator[Row]:
    # The English of these two lives in the registry of official channels.
    registry = MockOfficialChannelsAdapter()
    in_registry = {
        SafetyReply.SENDER_NOT_CONFIRMED: UNVERIFIED_CONTACT,
        SafetyReply.NOT_IN_REGISTRY: "synthetic-unknown-channel",
    }
    for reply in SafetyReply:
        contact = in_registry.get(reply)
        english = (
            registry.verify_identifier(contact).guidance
            if contact
            else safety_reply(reply, LocaleCode.EN)
        )
        for locale, language in LANGUAGES.items():
            translated = not contact or locale == LocaleCode.AR
            text = safety_reply(reply, locale) if translated else ""
            where = f"safety_replies.py {reply.name}"
            yield Row(language, "safety reply", where, english, "" if text == english else text)


def _written_out(node: ast.AST) -> str:
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(v.value) if isinstance(v, ast.Constant) else "{value}" for v in node.values
        )
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _inside(tree: ast.AST) -> Iterator[tuple[str, ast.AST]]:
    """Yield every node that is written for Juba Arabic, or that is not a text for people."""
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _JUBA_TEST_RE.search(ast.unparse(node.test)):
            yield from (("juba", inner) for part in node.body for inner in ast.walk(part))
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if key is not None and "LocaleCode.PGA" in ast.unparse(key):
                    yield from (("juba", inner) for inner in ast.walk(value))
        elif isinstance(node, ast.JoinedStr):
            yield from (("skip", inner) for inner in ast.walk(node) if inner is not node)
        elif isinstance(node, ast.Attribute) and node.attr == "split":
            yield from (("skip", inner) for inner in ast.walk(node))  # a word list


def _sentences_in_code() -> Iterator[Row]:
    for path in sorted(RUNTIME.rglob("*.py")):
        if path.name == "safety_replies.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        marked = list(_inside(tree))
        skipped = {id(node) for mark, node in marked if mark == "skip"}
        juba = {id(node) for mark, node in marked if mark == "juba"}
        for node in ast.walk(tree):
            text = "" if id(node) in skipped else _written_out(node)
            if len(text.split()) < 4 or _PATTERN_RE.search(text):
                continue
            where = f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 0)}"
            if id(node) in juba:
                yield Row(LANGUAGES[LocaleCode.PGA], "answer text", where, "", text)
            elif len(_ARABIC_WORD_RE.findall(text)) >= 4:
                yield Row(LANGUAGES[LocaleCode.AR], "answer text", where, "", text)


def _flat(value: object, name: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from _flat(inner, f"{name}.{key}".strip("."))
    elif isinstance(value, list):
        for i, inner in enumerate(value):
            yield from _flat(inner, f"{name}[{i}]")
    elif isinstance(value, str):
        yield name, value


def _web_page() -> Iterator[Row]:
    source = (ROOT / "apps" / "web" / "server.js").read_text(encoding="utf-8")
    tables = _WEB_TEXTS_RE.findall(source)
    if len(tables) != 2:
        raise SystemExit("The text tables were not found in apps/web/server.js")
    # Our own source, evaluated as the page would: the tables are JavaScript, not JSON.
    literal = ",".join(f"{name}:{table}" for name, table in tables)
    printed = subprocess.run(  # noqa: S603
        ["node", "-"],  # noqa: S607
        input=f"process.stdout.write(JSON.stringify({{{literal}}}))",
        capture_output=True,
        check=True,
        encoding="utf-8",
        timeout=30,
    ).stdout
    for table_name, by_locale in json.loads(printed).items():
        texts = {locale: dict(_flat(table)) for locale, table in by_locale.items()}
        for locale, language in LANGUAGES.items():
            for name, english in texts["en"].items():
                where = f"apps/web/server.js {table_name} {name}"
                yield Row(language, "web page", where, english, texts[locale.value].get(name, ""))


def _glossary() -> Iterator[Row]:
    path = ROOT / "ai" / "termbase" / "glossary.yaml"
    for term in yaml.safe_load(path.read_text(encoding="utf-8"))["terms"]:
        for locale, language in LANGUAGES.items():
            where = f"glossary.yaml {term['id']}"
            yield Row(language, "tax term", where, term["en"], term.get(locale.value, ""))


def _test_messages() -> Iterator[Row]:
    name = "contact-scams-and-officer-requests-dec2026.json"
    cases = json.loads((ROOT / "evals" / "datasets" / name).read_text(encoding="utf-8"))["cases"]
    for number, case in enumerate(cases, start=1):
        language = LANGUAGES.get(LocaleCode(case["locale"]))
        if language:
            meaning = f"written for: {case['topic']}, expected: {case['expected']}"
            yield Row(language, "test message", f"{name} case {number}", meaning, case["text"])


def review_rows() -> list[Row]:
    """All rows, the texts that protect people first."""
    rows = [
        *_safety_replies(),
        *_sentences_in_code(),
        *_web_page(),
        *_glossary(),
        *_test_messages(),
    ]
    return sorted(rows, key=lambda row: row.language)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    rows = review_rows()
    # The byte-order mark makes spreadsheet programs read the file as UTF-8.
    with Path(sys.argv[1]).open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(
            ["Language", "Kind", "Where", "English", "Text to review", "OK?", "Better wording"]
        )
        writer.writerows(rows)
    missing = sum(not row.text for row in rows)
    print(f"{len(rows)} texts written to {sys.argv[1]}, {missing} of them have no translation yet")


if __name__ == "__main__":
    main()
