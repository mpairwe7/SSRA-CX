"""Reads the text of a Word file (.docx) as a person sees it in Word (ADR-063).

The file is a zip file with XML parts. Everything in it comes from a stranger: what it says about its
own sizes is not believed, a part with a DOCTYPE is refused, and nothing outside the file is followed.
Macros, comments, the code of fields, embedded files and pictures are never read.

What the file states and Word does not show is counted and not passed on, as in a PDF (ADR-058).
"""

from __future__ import annotations

import io
import posixpath
import re
import struct
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any
from xml.etree.ElementTree import Element
from xml.parsers import expat

from reader.pages import DocumentRefusedError
from reader.stated import Cell, Grid, Row, page_with

MAX_ENTRIES = 2_000
MAX_PART_BYTES = 16 * 1024 * 1024
MAX_UNPACKED_BYTES = 32 * 1024 * 1024
MAX_ELEMENTS = 500_000
MAX_DEPTH = 100
_LONGEST_CHAIN_OF_STYLES = 20

_WORD_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_ENTRY_IN_LIST = b"PK\x01\x02"
_ENCRYPTED = 0x1

_OOXML = "http://schemas.openxmlformats.org"
_STRICT = "http://purl.oclc.org/ooxml"
_PREFIXES = {
    f"{_OOXML}/wordprocessingml/2006/main": "w",
    f"{_STRICT}/wordprocessingml/main": "w",
    f"{_OOXML}/officeDocument/2006/relationships": "r",
    f"{_STRICT}/officeDocument/relationships": "r",
    f"{_OOXML}/markup-compatibility/2006": "mc",
    f"{_OOXML}/drawingml/2006/main": "a",
    f"{_STRICT}/drawingml/main": "a",
    f"{_OOXML}/drawingml/2006/chart": "c",
    f"{_STRICT}/drawingml/chart": "c",
    f"{_OOXML}/drawingml/2006/diagram": "dgm",
    f"{_STRICT}/drawingml/diagram": "dgm",
    f"{_OOXML}/officeDocument/2006/math": "m",
    f"{_STRICT}/officeDocument/math": "m",
    "http://schemas.microsoft.com/office/word/2010/wordprocessingShape": "wps",
    "http://schemas.microsoft.com/office/word/2015/wordml/symex": "w16se",
    "urn:schemas-microsoft-com:vml": "v",
    "http://www.w3.org/XML/1998/namespace": "xml",
    f"{_OOXML}/package/2006/relationships": "",
    f"{_OOXML}/package/2006/content-types": "",
}
# A program shows the branch whose extensions it knows. Word knows those of its maker.
_KNOWN_EXTENSIONS = "http://schemas.microsoft.com/office/"

# What shows words that nobody reads: photos and scans, old drawings with text, charts, formulas.
_PICTURES = frozenset({"a:blip", "v:imagedata", "v:textpath", "c:chart", "dgm:relIds", "m:oMath"})
_LETTERS = frozenset({"w:t", "w:delText"})
_WRAPPERS = frozenset({"w:sdt", "w:sdtContent", "w:customXml", "w:smartTag", "w:ins"})
_WORD_RE = re.compile(r"\w+(?:[.,]\d+)*")
_HEADING_NAME_RE = re.compile(r"heading ([1-9])")
_COLOUR_RE = re.compile(r"[0-9a-fA-F]{6}")
_SPACES = str.maketrans("\t\r\n", "   ")
_RAISED = {
    "superscript": str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹"),
    "subscript": str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉"),
}
_NO_LETTER = "\ufffd"
_WHITE = "FFFFFF"
_SOME_FILL = "?"
"""A background whose colour nobody works out. Letters on it may be seen, whatever their colour."""
_SMALLEST_SEEN = 5  # Half points, so 2 pt is not seen.
_USUAL_SIZE = 20
_LARGE_LETTERS = 1.15  # Letters of 14 points above a text in 12.
_LONGEST_HEADING = 100
# A sentence, a value with its name, or a number is no heading, however bold it is.
_NO_HEADING_RE = re.compile(r"[.,;!?؟،؛]$|:\s*\S|^[\W\d_]*$")


def _refused() -> DocumentRefusedError:
    return DocumentRefusedError("unreadable_word_file")


def _too_large() -> DocumentRefusedError:
    return DocumentRefusedError("too_large_to_open")


# --- the zip file and its XML -----------------------------------------------------------------------


@lru_cache(maxsize=4_096)
def _short(name: str) -> str:
    """Return `w:p` for a name with the address of Word's namespace, whatever prefix the file has."""
    address, _, local = name.rpartition(" ")
    prefix = _PREFIXES.get(address, "?" if address else "")
    return f"{prefix}:{local}" if prefix else local


class _Package:
    """The parts of the file, unpacked within limits that hold for all of them together."""

    def __init__(self, data: bytes) -> None:
        # Python's reader makes an object of each entry, so the entries are counted before.
        if data.count(_ENTRY_IN_LIST) > MAX_ENTRIES:
            raise _too_large()
        self._archive = zipfile.ZipFile(io.BytesIO(data))
        entries = self._archive.infolist()
        self._entries = {entry.filename.lower(): entry for entry in entries}
        if len(self._entries) != len(entries):
            raise _refused()  # Each program could show another one of two parts with one name.
        if any(name.endswith("vbaproject.bin") for name in self._entries):
            raise _refused()
        self._bytes_left = MAX_UNPACKED_BYTES
        self._elements_left = MAX_ELEMENTS

    def _unpacked(self, name: str) -> bytes:
        entry = self._entries.get(name.lower())
        if entry is None or entry.flag_bits & _ENCRYPTED:
            raise _refused()
        if entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
            raise _refused()
        most = min(MAX_PART_BYTES, self._bytes_left)
        with self._archive.open(entry) as part:
            data = part.read(most + 1)
        if len(data) > most:
            raise _too_large()
        self._bytes_left -= len(data)
        return data

    def part(self, name: str) -> Element:
        """Return a part as a tree, with short names."""
        top = Element("")
        opened = [top]
        addresses: dict[str, str] = {}
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.buffer_text = True
        parser.buffer_size = 1024 * 1024

        def start(name: str, attributes: dict[str, str]) -> None:
            self._elements_left -= 1
            if self._elements_left < 0 or len(opened) > MAX_DEPTH:
                raise _too_large()
            element = Element(_short(name), {_short(k): v for k, v in attributes.items()})
            if element.tag == "mc:Choice":
                prefixes = element.get("Requires", "").split()
                element.set("Requires", " ".join(addresses.get(p, "?") for p in prefixes))
            opened[-1].append(element)
            opened.append(element)

        def text(letters: str) -> None:
            element = opened[-1]
            if element.tag in _LETTERS and not len(element):
                element.text = (element.text or "") + letters

        def refuse(*_: object) -> None:
            raise _refused()

        def declare(_version: str, encoding: str | None, _standalone: int) -> None:
            if encoding is not None and encoding.lower() not in {"utf-8", "utf-16"}:
                raise _refused()

        parser.XmlDeclHandler = declare
        parser.StartElementHandler = start
        parser.EndElementHandler = lambda _name: opened.pop()
        parser.CharacterDataHandler = text
        parser.StartNamespaceDeclHandler = lambda prefix, address: addresses.update(
            {prefix or "": address or ""}
        )
        parser.StartDoctypeDeclHandler = refuse
        parser.EntityDeclHandler = refuse
        parser.Parse(self._unpacked(name), True)
        return top[0]

    def relations(self, name: str) -> dict[str, tuple[str, str]]:
        """Return the kind and the part of each relation. One that leads out of the file is left out."""
        folder, file = posixpath.split(name)
        path = posixpath.join(folder, "_rels", f"{file}.rels")
        if path.lower() not in self._entries:
            return {}
        return {
            one.get("Id", ""): (
                one.get("Type", "").rpartition("/")[2],
                posixpath.normpath(posixpath.join("/", folder, one.get("Target", "")))[1:],
            )
            for one in self.part(path)
            if one.get("TargetMode", "Internal") == "Internal"
        }

    def main(self) -> str:
        """Return the name of the part with the document, if the file is a Word file without macros."""
        names = [part for kind, part in self.relations("").values() if kind == "officeDocument"]
        types = {
            (one.get("PartName") or one.get("Extension") or "").lower(): one.get("ContentType")
            for one in self.part("[Content_Types].xml")
        }
        for name in names[:1]:
            _, _, extension = name.lower().rpartition(".")
            if types.get(f"/{name.lower()}", types.get(extension)) == _WORD_TYPE:
                return name
        raise _refused()


# --- how letters look -------------------------------------------------------------------------------

_Look = dict[str, Any]
"""What decides whether letters are seen, and the level of a heading. A missing key is not stated."""


def _find(element: Element | None, *path: str) -> Element | None:
    """Return the first child of this name, the first child of that one, and so on."""
    for tag in path:
        element = None if element is None else element.find(tag)
    return element


def _value(element: Element) -> str:
    return element.get("w:val", "")


def _is_on(element: Element | None) -> bool:
    return element is not None and _value(element).lower() not in {"0", "false", "off"}


def _half_points(size: str) -> float | None:
    number = re.fullmatch(r"(\d{1,6}(?:\.\d{1,6})?)(pt)?", size)
    return None if number is None else float(number[1]) * (2 if number[2] else 1)


def _fill_of(shade: Element) -> str | None:
    """Return the background colour that a shade gives, or None if it gives none."""
    if _value(shade) not in {"clear", "nil", ""}:
        return _SOME_FILL
    fill = shade.get("w:fill", "")
    return fill if _COLOUR_RE.fullmatch(fill) else None


def _look_of(properties: Element | None) -> _Look:
    """Return what the properties of a run, a paragraph or a cell state themselves."""
    look: _Look = {}
    for one in properties if properties is not None else ():
        match one.tag:
            case "w:vanish":
                look["is_hidden"] = _is_on(one)
            case "w:b":
                look["is_bold"] = _is_on(one)
            case "w:bCs":
                look["is_bold_in_arabic"] = _is_on(one)
            case "w:color":
                look["colour"] = _value(one)
            case "w:shd":
                look["fill"] = _fill_of(one) or look.get("fill")
            case "w:highlight" if _value(one) != "none":
                look["fill"] = _SOME_FILL
            case "w:sz":
                look["size"] = _half_points(_value(one))
            case "w:szCs":
                look["size_of_arabic"] = _half_points(_value(one))
            case "w:rtl" | "w:cs":
                look["is_arabic"] = _is_on(one)
            case "w:vertAlign":
                look["raised"] = _value(one)
            case "w:outlineLvl":
                level = _value(one)
                look["heading"] = int(level) + 1 if re.fullmatch("[0-8]", level) else None
            case _:
                pass
    return {name: value for name, value in look.items() if value is not None or name == "heading"}


def _is_near(colour: str, other: str) -> bool:
    """Tell whether two colours are so near that nobody can read one on the other."""
    return all(abs(int(colour[i : i + 2], 16) - int(other[i : i + 2], 16)) < 16 for i in (0, 2, 4))


def _print_of(look: _Look) -> tuple[float, bool]:
    """Return the size of letters, and whether they are bold. Arabic letters have both of their own."""
    if look.get("is_arabic"):
        return look.get("size_of_arabic", _USUAL_SIZE), look.get("is_bold_in_arabic", False)
    return look.get("size", _USUAL_SIZE), look.get("is_bold", False)


def _is_seen(look: _Look) -> bool:
    if look.get("is_hidden") or _print_of(look)[0] < _SMALLEST_SEEN:
        return False
    colour, fill = look.get("colour", "auto"), look.get("fill", _WHITE)
    # A colour that is no number is the one that Word chooses, and Word chooses one that is seen.
    return not _COLOUR_RE.fullmatch(colour) or fill == _SOME_FILL or not _is_near(colour, fill)


class _Styles:
    def __init__(self, part: Element | None) -> None:
        self._known: dict[str, tuple[str, _Look]] = {}
        self._usual = ""
        self.defaults: _Look = {}
        if part is None:
            return
        self.defaults = _look_of(_find(part, "w:docDefaults", "w:rPrDefault", "w:rPr"))
        for style in part.iter("w:style"):
            name = style.find("w:name")
            # Word writes this name in English in every language, and only the id is translated.
            called = "" if name is None else _value(name).lower()
            heading = _HEADING_NAME_RE.fullmatch(called)
            look: _Look = {}
            if heading or called == "title":
                look["heading"] = int(heading[1]) if heading else 1
            look |= _look_of(style.find("w:pPr")) | _look_of(style.find("w:rPr"))
            if any(_fill_of(shade) for shade in style.iter("w:shd")):
                look["fill"] = _SOME_FILL  # A dark first row, as most tables of Word have it.
            based_on = style.find("w:basedOn")
            self._known[style.get("w:styleId", "")] = (
                "" if based_on is None else _value(based_on),
                look,
            )
            if style.get("w:type") == "paragraph" and style.get("w:default") in {"1", "true"}:
                self._usual = style.get("w:styleId", "")

    def look(self, named: Element | None, *, of_paragraph: bool = False) -> _Look:
        """Return the look of a style with that of the styles it rests on."""
        name = self._usual if named is None and of_paragraph else ""
        name = name if named is None else _value(named)
        look: _Look = {}
        for _ in range(_LONGEST_CHAIN_OF_STYLES):
            if name not in self._known:
                break
            name, own = self._known[name]
            look = own | look
        return look


def _look_of_shape(shape: Element) -> _Look:
    """Return the background of a text box, which lies on the page and not on a cell."""
    if shape.tag != "wps:wsp":
        colour = shape.get("fillcolor", "white").lower()
        is_plain = colour.startswith(("white", "#fff", "window"))
        is_filled = shape.get("filled", "t").lower() not in {"f", "false"} and not is_plain
        return {"fill": _SOME_FILL} if is_filled else {}
    own = shape.find("wps:spPr")
    fills = {one.tag: one for one in own} if own is not None else {}
    if "a:noFill" in fills:
        return {}
    if (colour := _find(shape, "wps:spPr", "a:solidFill", "a:srgbClr")) is not None:
        exact = colour.get("val", "")
        return {"fill": exact if _COLOUR_RE.fullmatch(exact) else _SOME_FILL}
    if fills.keys() & {"a:solidFill", "a:gradFill", "a:blipFill", "a:pattFill"}:
        return {"fill": _SOME_FILL}
    of_style = _find(shape, "wps:style", "a:fillRef")
    has_style = of_style is not None and of_style.get("idx") != "0"
    return {"fill": _SOME_FILL} if has_style else {}


# --- the text ---------------------------------------------------------------------------------------


@dataclass
class _Line:
    """A paragraph while it is read."""

    look: _Look
    around_box: _Look = field(default_factory=dict[str, Any])
    """The background of the shape that is being read."""
    letters: list[str] = field(default_factory=list[str])
    prints: set[tuple[float, bool]] = field(default_factory=set[tuple[float, bool]])
    """The sizes of its letters, each with whether they are bold."""
    boxes: list[Row | Grid] = field(default_factory=list[Row | Grid])
    """What stands in the text boxes that hang on the paragraph. They are read after it."""


def _mark_headings(blocks: list[Row | Grid]) -> None:
    """Mark the short lines in larger or bold letters, if the file names no heading by its style.

    Many people write a heading this way. A bold line has to stand right above a text or a table that is
    not bold, because a letterhead and a signature also have bold lines.
    """
    rows = [block for block in blocks if isinstance(block, Row)]
    if not rows or any(row.heading for row in rows):
        return
    letters = Counter[tuple[float, bool]]()
    for row in rows:
        letters[row.size, row.is_bold] += len(row.text)
    # `most_common` would load a module at its first call, and behind the lock no file opens.
    usual_size, is_usually_bold = max(letters, key=letters.__getitem__)
    for block, below in zip(blocks, [*blocks[1:], None], strict=True):
        if not isinstance(block, Row) or len(block.text) > _LONGEST_HEADING:
            continue
        if _NO_HEADING_RE.search(block.text.strip()):
            continue
        is_above_text = below is not None and not (isinstance(below, Row) and below.is_bold)
        if block.size >= _LARGE_LETTERS * usual_size:
            block.heading = 1
        elif block.is_bold and not is_usually_bold and is_above_text:
            block.heading = 2


def _words_in(element: Element) -> Counter[str]:
    """Return all words that an element states, whether they are seen or not."""
    letters: list[str] = []
    for one in element.iter():
        if one.tag in _LETTERS:
            letters.append(one.text or "")
        elif one.tag in {"w:p", "w:tab", "w:br"}:
            letters.append(" ")
    return Counter(_WORD_RE.findall("".join(letters)))


def _symbol(element: Element) -> str:
    """Return the sign of a font of signs. Only the numbers and marks of one font are known."""
    code = element.get("w:char", "")
    number = int(code, 16) % 0xF000 if re.fullmatch("[0-9a-fA-F]{1,4}", code) else 0
    is_known = element.get("w:font", "").lower() == "symbol" and 0x20 <= number < 0x40
    return chr(number) if is_known else _NO_LETTER


class _Document:
    def __init__(self, data: bytes) -> None:
        self._package = _Package(data)
        name = self._package.main()
        self._relations = self._package.relations(name)
        self._styles = _Styles(self._only("styles"))
        self._body = self._package.part(name)
        self._is_in_code: list[bool] = []
        """For each open field, whether its code goes on. What it shows comes after that."""
        self._notes: dict[str, list[str]] = {"footnote": [], "endnote": []}
        self.hidden_words = 0
        self.pictures = 0

    def _only(self, kind: str) -> Element | None:
        """Return the part of a kind that a file has once, if it is there."""
        names = [part for what, part in self._relations.values() if what == kind]
        return self._package.part(names[0]) if names else None

    def _leave_out(self, element: Element) -> None:
        self.hidden_words += _words_in(element).total()

    # Each part in its place

    def blocks(self) -> list[Row | Grid]:
        """Return the paragraphs and tables in the order in which a person reads them."""
        before, after = self._headers_and_footers()
        body = self._part(self._body)
        _mark_headings(body)
        found = [*before, *body]
        for kind, seen in self._notes.items():
            part = self._only(f"{kind}s")
            notes = {} if part is None else {n.get("w:id", ""): n for n in part}
            for number in dict.fromkeys(seen):
                if number not in notes:
                    raise _refused()
                found += self._part(notes.pop(number))
            for left in notes.values():
                self._leave_out(left)
        return [*found, *after]

    def _part(self, part: Element) -> list[Row | Grid]:
        self._is_in_code = []
        return self._blocks(part, {})

    def _headers_and_footers(self) -> tuple[list[Row | Grid], list[Row | Grid]]:
        """Return the headers of the first section, and all others that a page shows.

        They come once, though they stand on many pages.
        """
        settings = self._only("settings")
        has_even = settings is not None and _is_on(settings.find("w:evenAndOddHeaders"))
        order = {"first": 0, "default": 1, "even": 2}
        shown: dict[str, bool] = {}
        """Each part that a page shows, and whether it is a header of the first section."""
        left_out: set[str] = set()
        for number, section in enumerate(self._body.iter("w:sectPr")):
            is_used = {"first": _is_on(section.find("w:titlePg")), "even": has_even}
            used = [one for one in section if one.tag in {"w:headerReference", "w:footerReference"}]
            for one in sorted(used, key=lambda one: order.get(one.get("w:type", ""), 1)):
                _, name = self._relations.get(one.get("r:id", ""), ("", ""))
                if is_used.get(one.get("w:type", ""), True):
                    shown.setdefault(name, number == 0 and one.tag == "w:headerReference")
                else:
                    left_out.add(name)
        first: list[Row | Grid] = []
        others: list[Row | Grid] = []
        known: list[list[Row | Grid]] = []
        for name, is_letterhead in shown.items():
            blocks = self._part(self._package.part(name))
            if blocks not in known:
                known.append(blocks)
                (first if is_letterhead else others).extend(blocks)
        for name in sorted(left_out - shown.keys()):
            self._leave_out(self._package.part(name))
        return first, others

    # Paragraphs and tables

    def _branch(self, element: Element) -> Element:
        """Return the one branch that Word shows, and count what only another one states."""
        shown = element.find("mc:Fallback")
        for one in element:
            needs = one.get("Requires", "?").split()
            if one.tag == "mc:Choice" and all(n.startswith(_KNOWN_EXTENSIONS) for n in needs):
                shown = one
                break
        if shown is None:
            shown = Element("")
        words = _words_in(shown)
        for one in element:
            if one is not shown:
                self.hidden_words += (_words_in(one) - words).total()
        return shown

    def _blocks(self, element: Element, around: _Look) -> list[Row | Grid]:
        """Return the paragraphs and tables inside an element. `around` is the look of its place."""
        found: list[Row | Grid] = []
        for one in element:
            match one.tag:
                case "w:p":
                    found += self._paragraph(one, around)
                case "w:tbl":
                    found += self._table(one, around)
                case "w:del" | "w:moveFrom":
                    self._leave_out(one)
                case "w:altChunk":
                    raise _refused()  # A part in another format, which Word would show here.
                case "mc:AlternateContent":
                    found += self._blocks(self._branch(one), around)
                case _:
                    found += self._blocks(one, around)
        return found

    def _paragraph(self, element: Element, around: _Look) -> list[Row | Grid]:
        own = element.find("w:pPr")
        style = _find(own, "w:pStyle")
        look = self._styles.defaults | around
        look |= self._styles.look(style, of_paragraph=True) | _look_of(own)
        line = _Line(look)
        self._read(element, line)
        rows = "".join(line.letters).split("\n")
        size = min((size for size, _ in line.prints), default=0.0)
        is_bold = all(is_bold for _, is_bold in line.prints)
        printed = [Row(row, look.get("heading"), size, is_bold) for row in rows if row.strip()]
        return [*printed, *line.boxes]

    def _below(self, element: Element, tag: str) -> Iterator[Element]:
        """Yield the rows of a table or the cells of a row, also those in a wrapper."""
        for one in element:
            if one.tag == tag:
                yield one
            elif one.tag in _WRAPPERS:
                yield from self._below(one, tag)
            elif one.tag == "mc:AlternateContent":
                yield from self._below(self._branch(one), tag)

    def _table(self, element: Element, around: _Look) -> list[Row | Grid]:
        own = element.find("w:tblPr")
        style = _find(own, "w:tblStyle")
        look = around | self._styles.look(style) | _look_of(own)
        cells: list[tuple[Cell, list[Row | Grid]]] = []
        merged: dict[int, Cell] = {}
        widths: set[int] = set()
        rows = list(self._below(element, "w:tr"))
        for number, row in enumerate(rows):
            column = _count(_find(row, "w:trPr", "w:gridBefore"), least=0)
            for one in self._below(row, "w:tc"):
                width = _count(_find(one, "w:tcPr", "w:gridSpan"), least=1)
                joins = _find(one, "w:tcPr", "w:vMerge")
                above = merged.pop(column, None)
                if joins is not None and _value(joins) != "restart" and above is not None:
                    above.row_span = number - above.row + 1
                    merged[column] = above
                    self._leave_out(one)
                else:
                    cell = Cell(number, column, [], 1, width)
                    if joins is not None:
                        merged[column] = cell
                    of_cell = _look_of(one.find("w:tcPr"))
                    cells.append((cell, self._blocks(one, look | of_cell)))
                column += width
            widths.add(column + _count(_find(row, "w:trPr", "w:gridAfter"), least=0))
        columns = max(widths, default=0)
        is_arranging = min(len(rows), columns) < 2
        for cell, content in cells:
            cell.content = [block for block in content if isinstance(block, Row)]
            is_arranging = is_arranging or len(cell.content) < len(content)
        if is_arranging:
            # A frame, two columns of a letter, or a table around tables. It has no columns to name.
            return [block for _, content in cells for block in content]
        return [Grid(len(rows), columns, len(widths) == 1, [cell for cell, _ in cells])]

    # Letters

    def _read(self, element: Element, line: _Line) -> None:
        for one in element:
            self._read_one(one, line)

    def _read_one(self, one: Element, line: _Line) -> None:
        """Read what stands in a paragraph, in a run or in a drawing."""
        match one.tag:
            case "w:r":
                self._run(one, line)
            case "w:del" | "w:moveFrom":
                self._leave_out(one)
            case "mc:AlternateContent":
                self._read(self._branch(one), line)
            case "w:txbxContent":
                line.boxes += self._blocks(one, line.around_box)
            case "wps:wsp" | "v:shape" | "v:rect" | "v:roundrect" | "v:oval":
                outer, line.around_box = line.around_box, _look_of_shape(one)
                self._read(one, line)
                line.around_box = outer
            case _:
                self.pictures += one.tag in _PICTURES
                self._read(one, line)

    def _run(self, element: Element, line: _Line) -> None:
        own = element.find("w:rPr")
        style = _find(own, "w:rStyle")
        look = line.look | self._styles.look(style) | _look_of(own)
        if look.get("is_hidden"):
            self._leave_out(element)
        else:
            self._content(element, look, line)

    def _content(self, run: Element, look: _Look, line: _Line) -> None:
        for one in run:
            match one.tag:
                case "w:t":
                    text = (one.text or "").translate(_SPACES)
                    kept = text if one.get("xml:space") == "preserve" else text.strip(" ")
                    self._say(kept.translate(_RAISED.get(look.get("raised", ""), {})), look, line)
                case "w:tab" | "w:ptab":
                    self._say("\t", look, line)
                case "w:br" | "w:cr":
                    self._say("\n", look, line)
                case "w:noBreakHyphen":
                    self._say("-", look, line)
                case "w:sym":
                    self._say(_symbol(one), look, line)
                case "w16se:symEx":
                    self._say(_NO_LETTER, look, line)
                case "mc:AlternateContent":
                    self._content(self._branch(one), look, line)
                case "w:fldChar":
                    self._field(one.get("w:fldCharType", ""))
                case "w:footnoteReference" | "w:endnoteReference":
                    self._notes[one.tag[2:-9]].append(one.get("w:id", ""))
                case _:
                    self._read_one(one, line)

    def _field(self, mark: str) -> None:
        if mark == "begin":
            self._is_in_code.append(True)
        elif mark == "separate" and self._is_in_code:
            self._is_in_code[-1] = False
        elif mark == "end" and self._is_in_code:
            self._is_in_code.pop()

    def _say(self, text: str, look: _Look, line: _Line) -> None:
        if not any(self._is_in_code) and (text in {"\t", "\n"} or _is_seen(look)):
            line.letters.append(text)
            if text.strip():
                line.prints.add(_print_of(look))
        else:
            self.hidden_words += len(_WORD_RE.findall(text))


def _count(element: Element | None, *, least: int) -> int:
    """Return a number of columns. A wrong one is the least, and a huge one is refused later."""
    value = "" if element is None else _value(element)
    return max(least, int(value)) if re.fullmatch(r"\d{1,6}", value) else least


def word_page(data: bytes) -> dict[str, Any]:
    """Return the one page of a Word file, or raise `DocumentRefusedError`."""
    try:
        document = _Document(data)
        blocks = document.blocks()
    except (
        zipfile.BadZipFile,
        zlib.error,
        struct.error,
        expat.ExpatError,
        EOFError,
        LookupError,
        NotImplementedError,
        OSError,
        OverflowError,
        RuntimeError,
        ValueError,
    ) as exc:
        raise _refused() from exc
    return page_with(blocks, hidden_words=document.hidden_words, unread_pictures=document.pictures)
