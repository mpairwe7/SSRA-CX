"""Reads the text of a Word file (.docx) as a person sees it in Word (ADR-063).

The file is a zip file with XML parts. Everything in it comes from a stranger: what it says about its
own sizes is not believed, a part with a DOCTYPE is refused, and nothing outside the file is followed.
Macros, comments, the code of fields, embedded files and pictures are never read.

What the file states and Word does not show is counted and not passed on, as in a PDF (ADR-058).
"""

from __future__ import annotations

import colorsys
import io
import posixpath
import re
import struct
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any
from xml.etree.ElementTree import Element
from xml.parsers import expat

from reader.pages import DocumentRefusedError
from reader.stated import (
    MAX_CELLS,
    MAX_LETTERS,
    TURNED,
    TURNED_BACK,
    Cell,
    Grid,
    Row,
    kept_turned,
    page_with,
)

MAX_ENTRIES = 2_000
MAX_PART_BYTES = 16 * 1024 * 1024
MAX_UNPACKED_BYTES = 32 * 1024 * 1024
MAX_ELEMENTS = 500_000
MAX_ATTRIBUTES = 500_000
MAX_DEPTH = 100
MAX_VERSIONS_INSIDE = 3
MAX_STATED_LETTERS = 10 * MAX_LETTERS
"""With the letters that nobody sees, and those that stand in two versions."""
# A parser repeats the address of a namespace in each name that has it.
MAX_ADDRESS = 1_000
_LONGEST_CHAIN_OF_STYLES = 20

_WORD_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_ENTRY_IN_LIST = b"PK\x01\x02"
_ENCRYPTED = 0x1

_OOXML = "http://schemas.openxmlformats.org"
_STRICT = "http://purl.oclc.org/ooxml"
_RELATIONS = frozenset(
    {f"{_OOXML}/officeDocument/2006/relationships", f"{_STRICT}/officeDocument/relationships"}
)
_OFFICE = "http://schemas.microsoft.com/office"
# What newer versions of Word understand beside the standard. Of two versions in a file, a program shows
# the first one of which it knows all extensions.
_EXTENSIONS = {
    f"{_OFFICE}/word/2006/wordml": "wne",
    f"{_OFFICE}/word/2010/wordml": "w14",
    f"{_OFFICE}/word/2010/wordprocessingCanvas": "wpc",
    f"{_OFFICE}/word/2010/wordprocessingDrawing": "wp14",
    f"{_OFFICE}/word/2010/wordprocessingGroup": "wpg",
    f"{_OFFICE}/word/2010/wordprocessingInk": "wpi",
    f"{_OFFICE}/word/2010/wordprocessingShape": "wps",
    f"{_OFFICE}/word/2012/wordml": "w15",
    f"{_OFFICE}/word/2012/wordprocessingDrawing": "wp15",
    f"{_OFFICE}/word/2015/wordml/symex": "w16se",
    f"{_OFFICE}/word/2016/wordml/cid": "w16cid",
    f"{_OFFICE}/word/2018/wordml": "w16",
    f"{_OFFICE}/word/2018/wordml/cex": "w16cex",
    f"{_OFFICE}/word/2020/wordml/sdtdatahash": "w16sdtdh",
    f"{_OFFICE}/word/2023/wordml/word16du": "w16du",
    f"{_OFFICE}/word/2024/wordml/sdtformatlock": "w16sdtfl",
    f"{_OFFICE}/drawing/2010/main": "a14",
    f"{_OFFICE}/drawing/2010/picture": "pic14",
    f"{_OFFICE}/drawing/2012/main": "a15",
    f"{_OFFICE}/drawing/2014/main": "a16",
    f"{_OFFICE}/drawing/2016/ink": "aink",
    f"{_OFFICE}/drawing/2016/SVG/main": "asvg",
    f"{_OFFICE}/drawing/2017/model3d": "am3d",
    f"{_OFFICE}/drawing/2007/8/2/chart": "c14",
    f"{_OFFICE}/drawing/2012/chart": "c15",
    f"{_OFFICE}/drawing/2014/chartex": "cx",
    f"{_OFFICE}/drawing/2015/9/8/chartex": "cx",
    f"{_OFFICE}/drawing/2015/10/21/chartex": "cx",
    f"{_OFFICE}/drawing/2016/5/9/chartex": "cx",
    f"{_OFFICE}/drawing/2016/5/10/chartex": "cx",
    f"{_OFFICE}/drawing/2016/5/11/chartex": "cx",
    f"{_OFFICE}/drawing/2016/5/12/chartex": "cx",
    f"{_OFFICE}/drawing/2016/5/13/chartex": "cx",
    f"{_OFFICE}/drawing/2016/5/14/chartex": "cx",
    f"{_OFFICE}/2019/extlst": "oel",
}
_PREFIXES = _EXTENSIONS | {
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
    f"{_OOXML}/drawingml/2006/lockedCanvas": "lc",
    f"{_STRICT}/drawingml/lockedCanvas": "lc",
    f"{_OOXML}/drawingml/2006/picture": "pic",
    f"{_STRICT}/drawingml/picture": "pic",
    f"{_OOXML}/drawingml/2006/wordprocessingDrawing": "wp",
    f"{_STRICT}/drawingml/wordprocessingDrawing": "wp",
    f"{_OOXML}/officeDocument/2006/math": "m",
    f"{_STRICT}/officeDocument/math": "m",
    "urn:schemas-microsoft-com:office:office": "o",
    "urn:schemas-microsoft-com:office:word": "w10",
    "urn:schemas-microsoft-com:vml": "v",
    "http://www.w3.org/XML/1998/namespace": "xml",
    f"{_OOXML}/package/2006/relationships": "",
    f"{_OOXML}/package/2006/content-types": "",
}
# Word leaves out what stands in an element that it does not know, or it refuses the file.
_NOT_KNOWN = "?:"

# What shows words that nobody reads: photos and scans, old drawings with text, charts, formulas, ink,
# and the text of a shape that was pasted from a slide.
_PICTURES = frozenset(
    "a:blip a:t v:imagedata v:textpath c:chart cx:chart dgm:relIds m:oMath w14:contentPart".split()
)
_ABOUT_A_DRAWING = frozenset({"wp:docPr", "wps:cNvPr", "wpg:cNvPr", "wpc:cNvPr"})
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
_BLACK, _WHITE = "000000", "FFFFFF"
_SOME_FILL = "?"
"""The background of a shape whose colour nobody works out. Letters on it count as seen."""
_NO_COLOUR = "!"
"""A colour that the file does not explain. It could be that of the letters or of the paper."""
_MARKERS = {
    "black": _BLACK,
    "blue": "0000FF",
    "cyan": "00FFFF",
    "darkBlue": "000080",
    "darkCyan": "008080",
    "darkGray": "808080",
    "darkGreen": "008000",
    "darkMagenta": "800080",
    "darkRed": "800000",
    "darkYellow": "808000",
    "green": "00FF00",
    "lightGray": "C0C0C0",
    "magenta": "FF00FF",
    "red": "FF0000",
    "white": _WHITE,
    "yellow": "FFFF00",
}
# For each name of a colour: its name in the settings, which can say that it stands for another one, and
# the one that it stands for if they do not. Then the names in the theme, where they differ.
_THEME_NAMES = {
    "background1": ("bg1", "light1"),
    "text1": ("t1", "dark1"),
    "background2": ("bg2", "light2"),
    "text2": ("t2", "dark2"),
    **{name: (name, name) for name in ("hyperlink", "followedHyperlink")},
    **{name: (name, name) for name in (f"accent{number}" for number in range(1, 7))},
    **{name: ("", name) for name in ("light1", "dark1", "light2", "dark2")},
}
_IN_THEME = {
    "light1": "lt1",
    "dark1": "dk1",
    "light2": "lt2",
    "dark2": "dk2",
    "hyperlink": "hlink",
    "followedHyperlink": "folHlink",
}
_IN_SHAPES = {
    "lt1": "light1",
    "dk1": "dark1",
    "lt2": "light2",
    "dk2": "dark2",
    "bg1": "background1",
    "tx1": "text1",
    "bg2": "background2",
    "tx2": "text2",
    "hlink": "hyperlink",
    "folHlink": "followedHyperlink",
}
# What Word takes for a file without a theme.
_USUAL_THEME = {
    "lt1": _WHITE,
    "dk1": _BLACK,
    "lt2": "E7E6E6",
    "dk2": "44546A",
    "accent1": "4472C4",
    "accent2": "ED7D31",
    "accent3": "A5A5A5",
    "accent4": "FFC000",
    "accent5": "5B9BD5",
    "accent6": "70AD47",
    "hlink": "0563C1",
    "folHlink": "954F72",
}
_OF_SYSTEM = {"window": _WHITE, "windowText": _BLACK}
_MOST_GROUNDS = 12
"""Tables inside each other can give a cell many possible backgrounds. No normal file has more."""
_MOST_SHAPES_BELOW = 50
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
        self._attributes_left = MAX_ATTRIBUTES
        self._letters_left = MAX_STATED_LETTERS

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
        versions = 0
        addresses: dict[str, list[str]] = {}
        """What each prefix stands for where the parser is, with the innermost meaning last."""
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.buffer_text = True
        parser.buffer_size = 1024 * 1024

        def start(name: str, attributes: dict[str, str]) -> None:
            nonlocal versions
            tag = _short(name) if " " in name else _NOT_KNOWN + name
            element = Element(tag, {_short(k): v for k, v in attributes.items()})
            versions += tag == "mc:AlternateContent"
            self._elements_left -= 1
            self._attributes_left -= len(attributes)
            if min(self._elements_left, self._attributes_left) < 0 or len(opened) > MAX_DEPTH:
                raise _too_large()
            if versions > MAX_VERSIONS_INSIDE:
                raise _too_large()
            if tag == "mc:Choice":
                prefixes = element.get("Requires", "").split()
                element.set("Requires", " ".join((addresses.get(p) or ["?"])[-1] for p in prefixes))
            opened[-1].append(element)
            opened.append(element)

        def end(_name: str) -> None:
            nonlocal versions
            versions -= opened.pop().tag == "mc:AlternateContent"

        def text(letters: str) -> None:
            element = opened[-1]
            if element.tag in _LETTERS and not len(element):
                self._letters_left -= len(letters)
                if self._letters_left < 0:
                    raise _too_large()
                element.text = (element.text or "") + letters

        def declare_prefix(prefix: str | None, address: str | None) -> None:
            if len(address or "") > MAX_ADDRESS:
                raise _too_large()
            addresses.setdefault(prefix or "", []).append(address or "")

        def refuse(*_: object) -> None:
            raise _refused()

        def declare(_version: str, encoding: str | None, _standalone: int) -> None:
            if encoding is not None and encoding.lower() not in {"utf-8", "utf-16"}:
                raise _refused()

        parser.XmlDeclHandler = declare
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = text
        parser.StartNamespaceDeclHandler = declare_prefix
        parser.EndNamespaceDeclHandler = lambda prefix: addresses[prefix or ""].pop()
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
        stated = self.part(path).findall("Relationship")
        if len({one.get("Id") for one in stated}) != len(stated):
            raise _refused()
        found: dict[str, tuple[str, str]] = {}
        for one in stated:
            address, _, kind = one.get("Type", "").rpartition("/")
            target = posixpath.normpath(posixpath.join("/", folder, one.get("Target", "")))[1:]
            if one.get("TargetMode", "Internal") == "Internal":
                found[one.get("Id", "")] = (kind if address in _RELATIONS else "", target)
        return found

    def main(self) -> str:
        """Return the name of the part with the document, if the file is a Word file without macros."""
        names = [part for kind, part in self.relations("").values() if kind == "officeDocument"]
        types = {
            (one.get("PartName") or one.get("Extension") or "").lower(): one.get("ContentType")
            for one in self.part("[Content_Types].xml")
            if one.tag in {"Default", "Override"}
        }
        if len(names) != 1:
            raise _refused()
        _, _, extension = names[0].lower().rpartition(".")
        if types.get(f"/{names[0].lower()}", types.get(extension)) != _WORD_TYPE:
            raise _refused()
        return names[0]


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


_Colours = dict[str, str]
"""The colours of the theme, by the names that Word has for them."""


@lru_cache(maxsize=4_096)
def _mixed(colour: str, other: str, share: float) -> str:
    """Return a colour with a share of another one in it."""
    parts = ((int(colour[i : i + 2], 16), int(other[i : i + 2], 16)) for i in (0, 2, 4))
    return "".join(f"{round(own + (new - own) * share):02X}" for own, new in parts)


def _of_system(one: Element) -> str:
    return one.get("lastClr") or _OF_SYSTEM.get(one.get("val", ""), "")


def _colours_of(theme: Element | None, settings: Element | None) -> _Colours:
    exact = _USUAL_THEME
    if theme is not None:
        slots = _find(theme, "a:themeElements", "a:clrScheme")
        exact = {
            slot.tag[2:]: _of_system(one) if one.tag == "a:sysClr" else one.get("val", "")
            for slot in (slots if slots is not None else ())
            for one in slot
        }
    mapping = _find(settings, "w:clrSchemeMapping")
    colours: _Colours = {}
    for name, (in_settings, usual) in _THEME_NAMES.items():
        meant = usual if mapping is None else mapping.get(f"w:{in_settings}", usual)
        colour = exact.get(_IN_THEME.get(meant, meant), "")
        if _COLOUR_RE.fullmatch(colour):
            colours[name] = colour
    return colours


def _colour(one: Element, stated: str, of_theme: str, colours: _Colours) -> str:
    """Return the colour that an element names. Word takes the one of the theme, if there is one."""
    name = one.get(f"w:{of_theme}", "none")
    if name == "none":
        return one.get(f"w:{stated}", "")
    colour = colours.get(name, _NO_COLOUR)
    for change, towards in (("Tint", _WHITE), ("Shade", _BLACK)):
        kept = one.get(f"w:{of_theme.removesuffix('Color')}{change}", "FF")
        if colour == _NO_COLOUR or not re.fullmatch("[0-9a-fA-F]{1,2}", kept):
            return _NO_COLOUR
        colour = _mixed(towards, colour, int(kept, 16) / 255)
    return colour


def _fill_of(shade: Element, colours: _Colours) -> str:
    """Return the background colour that a shade gives, or "" if it gives none."""
    pattern = _value(shade)
    fill = _colour(shade, "fill", "themeFill", colours)
    has_fill = fill == _NO_COLOUR or _COLOUR_RE.fullmatch(fill)
    if pattern in {"", "clear", "nil"}:
        return fill if has_fill and pattern != "nil" else ""
    dots = _colour(shade, "color", "themeColor", colours)
    if _NO_COLOUR in {dots, fill}:
        return _NO_COLOUR
    percent = re.fullmatch(r"pct(\d{1,2})", pattern)
    share = 1.0 if pattern == "solid" else int(percent[1]) / 100 if percent else 0.5
    dots = dots if _COLOUR_RE.fullmatch(dots) else _BLACK
    return _mixed(fill if has_fill else _WHITE, dots, share)


def _look_of(properties: Element | None, colours: _Colours) -> _Look:
    """Return what the properties of a run, a paragraph or a cell state themselves."""
    look: _Look = {}
    for one in properties if properties is not None else ():
        match one.tag:
            case "w:vanish":
                look["is_hidden"] = _is_on(one)
            case "w:strike":
                look["is_struck"] = _is_on(one)
            case "w:dstrike":
                look["is_struck_twice"] = _is_on(one)
            case "w:b":
                look["is_bold"] = _is_on(one)
            case "w:bCs":
                look["is_bold_in_arabic"] = _is_on(one)
            case "w:color":
                look["colour"] = _colour(one, "val", "themeColor", colours)
            case "w:shd":
                look["fill"] = _fill_of(one, colours)
            case "w:highlight":
                look["marker"] = _MARKERS.get(_value(one), "")
            case "w:sz":
                look["size"] = _half_points(_value(one))
            case "w:szCs":
                look["size_of_arabic"] = _half_points(_value(one))
            case "w:rtl" | "w:cs":
                look["is_arabic"] = _is_on(one)
            case "w:vertAlign":
                look["raised"] = _value(one)
            case "w:position":
                way = "subscript" if _value(one).startswith("-") else "superscript"
                look["moved"] = way if re.search("[1-9]", _value(one)) else ""
            case "w:outlineLvl":
                level = _value(one)
                look["heading"] = int(level) + 1 if re.fullmatch("[0-8]", level) else None
            case _:
                pass
    return {name: value for name, value in look.items() if value is not None or name == "heading"}


# The standard calls these toggle properties. Two styles that both have one cancel each other.
_TOGGLES = ("is_hidden", "is_struck", "is_bold", "is_bold_in_arabic")


def _laid_on(ground: _Look, own: _Look) -> _Look:
    """Return the look of what lies on something, which is seen through a shade without a colour."""
    return ground | own | {"fill": own.get("fill") or ground.get("fill", "")}


def _is_near(colour: str, other: str) -> bool:
    """Tell whether two colours may be so near that nobody can read one on the other."""
    # A colour that is no number is the one that Word chooses, and Word chooses one that is seen.
    if other == _SOME_FILL or not (colour == _NO_COLOUR or _COLOUR_RE.fullmatch(colour)):
        return False
    if _NO_COLOUR in {colour, other}:
        return True
    return all(abs(int(colour[i : i + 2], 16) - int(other[i : i + 2], 16)) < 16 for i in (0, 2, 4))


def _print_of(look: _Look) -> tuple[float, bool]:
    """Return the size of letters, and whether they are bold. Arabic letters have both of their own."""
    if look.get("is_arabic"):
        return look.get("size_of_arabic", _USUAL_SIZE), look.get("is_bold_in_arabic", False)
    return look.get("size", _USUAL_SIZE), look.get("is_bold", False)


@lru_cache(maxsize=4_096)
def _is_readable(colours: str, grounds: str) -> bool:
    """Tell whether each of these colours can be read on each of these backgrounds."""
    return not any(_is_near(one, ground) for one in colours.split() for ground in grounds.split())


def _joined(several: Iterable[str]) -> str:
    """Return each colour of several texts once."""
    return " ".join(dict.fromkeys(" ".join(several).split()))


def _is_seen(look: _Look) -> bool:
    is_struck = look.get("is_struck") or look.get("is_struck_twice")
    if look.get("is_hidden") or is_struck or _print_of(look)[0] < _SMALLEST_SEEN:
        return False
    pair = look.get("colour", "auto"), look.get("marker") or look.get("fill") or _WHITE
    of_table, pairs = look.get("of_table", (None, ()))
    return all(_is_readable(*one) for one in (pairs if pair == of_table else [pair]))


_WHOLE = "wholeTable"


def _parts_at(
    switches: Element | None, row: int, rows: int, cell: int, cells: int
) -> list[list[str]]:
    """Return the parts of a table that a cell belongs to and whose own look is switched on.

    The first two groups are bands. A cell lies in one of each group, and nobody works out in which one.
    In the other groups, the later ones lie on the earlier ones.
    """
    if switches is None:
        return []
    value = switches.get("w:val", "")
    bits = int(value, 16) if re.fullmatch("[0-9a-fA-F]{1,4}", value) else 0

    def is_on(name: str, bit: int) -> bool:
        stated = switches.get(f"w:{name}")
        return bool(bits & bit) if stated is None else stated in {"1", "true", "on"}

    columns = [] if is_on("noVBand", 0x400) else ["band1Vert", "band2Vert"]
    bands = [] if is_on("noHBand", 0x200) else ["band1Horz", "band2Horz"]
    side = "firstCol" if cell == 0 and is_on("firstColumn", 0x80) else ""
    side = side or ("lastCol" if cell == cells - 1 and is_on("lastColumn", 0x100) else "")
    edge = "firstRow" if row == 0 and is_on("firstRow", 0x20) else ""
    edge = edge or ("lastRow" if row == rows - 1 and is_on("lastRow", 0x40) else "")
    corner = f"{'n' if edge == 'firstRow' else 's'}{'w' if side == 'firstCol' else 'e'}Cell"
    return [columns, bands, [one for one in (side, edge, corner if side and edge else "") if one]]


class _Styles:
    def __init__(self, part: Element | None, colours: _Colours) -> None:
        self._known: dict[tuple[str, str], tuple[str, dict[str, _Look]]] = {}
        """For each kind and name of a style the one that it rests on, and the look of each part of a table.

        Word takes no notice of a style of another kind, so letters cannot take one of a paragraph.
        """
        self._looks: dict[tuple[str, str, str], _Look] = {}
        self._usual: dict[str, str] = {}
        self.defaults: _Look = {}
        if part is None:
            return
        self.defaults = _look_of(_find(part, "w:docDefaults", "w:rPrDefault", "w:rPr"), colours)

        def stated(style: Element) -> _Look:
            look: _Look = {}
            for properties in ("w:pPr", "w:rPr", "w:tblPr", "w:tcPr"):
                look |= _look_of(style.find(properties), colours)
            return look

        for style in part.findall("w:style"):
            label = style.find("w:name")
            # Word writes this name in English in every language, and only the id is translated.
            called = "" if label is None else _value(label).lower()
            heading = _HEADING_NAME_RE.fullmatch(called)
            look: _Look = {}
            if heading or called == "title":
                look["heading"] = int(heading[1]) if heading else 1
                look["is_title"] = heading is None
            looks = {_WHOLE: look | stated(style)}
            for one in style.findall("w:tblStylePr"):
                part_of_table = one.get("w:type", "")
                looks[part_of_table] = looks.get(part_of_table, {}) | stated(one)
            based_on = style.find("w:basedOn")
            kind, name = style.get("w:type", "paragraph"), style.get("w:styleId", "")
            self._known[kind, name] = (
                "" if based_on is None else _value(based_on),
                looks,
            )
            if style.get("w:default") in {"1", "true", "on"}:
                self._usual[kind] = name

    def added(self, ground: _Look, of_style: _Look) -> _Look:
        """Return the look of a style as it is on letters that have the look of another style already."""
        toggled = {
            name: self.defaults.get(name, False) or ground.get(name, False) != of_style[name]
            for name in _TOGGLES
            if name in of_style
        }
        return of_style | toggled

    def _name(self, kind: str, named: Element | None) -> str:
        """Return the name of a style, or of the usual one if there is none of this kind and name."""
        name = "" if named is None else _value(named)
        return name if (kind, name) in self._known else self._usual.get(kind, "")

    def of_paragraph(self, named: Element | None) -> _Look:
        """Return the look of a style with that of the styles it rests on."""
        return self._look("paragraph", self._name("paragraph", named), _WHOLE)

    def of_letters(self, named: Element | None) -> _Look:
        return self._look("character", "" if named is None else _value(named), _WHOLE)

    def _look(self, kind: str, name: str, part: str) -> _Look:
        wanted = kind, name, part
        if wanted in self._looks:
            return self._looks[wanted]
        look: _Look = {}
        for _ in range(_LONGEST_CHAIN_OF_STYLES):
            if (kind, name) not in self._known:
                break
            name, looks = self._known[kind, name]
            look = looks.get(part, {}) | look
        self._looks[wanted] = look
        return look

    def look_of_cell(self, named: Element | None, parts: list[list[str]], below: str) -> _Look:
        """Return the look that the style of a table gives a cell. `below` is the colour below it."""
        name = self._name("table", named)
        look = self._look("table", name, _WHOLE)
        pairs = [(look.get("colour", self.defaults.get("colour", "auto")), look.get("fill", ""))]
        """The colour of the letters and that of the background, for each look that the cell can have."""
        for number, group in enumerate(parts):
            looks = [self._look("table", name, part) for part in group]
            # One band after another gives a look of its own, and the other parts change each look.
            for together in [looks] if number < 2 else [[one] for one in looks]:
                pairs = [
                    (one.get("colour", colour), one.get("fill", fill))
                    for colour, fill in pairs
                    for one in together or [{}]
                ]
            for one in looks:
                look = look | one
        pairs = list(dict.fromkeys((colour, fill or below) for colour, fill in pairs))
        colours, grounds = (_joined(several) for several in zip(*pairs, strict=True))
        if len(grounds.split()) > _MOST_GROUNDS:
            return look | {"colour": colours, "fill": _NO_COLOUR}
        every = {"colour": colours, "fill": grounds}
        # What the cell or its letters state themselves counts for each look.
        return look | every | {"of_table": ((colours, grounds), pairs)}


def _changed(colour: str, change: Element) -> str:
    """Return a colour of a shape after one change, or `_NO_COLOUR` if nobody works it out."""
    value = change.get("val", "")
    if colour == _NO_COLOUR or not re.fullmatch(r"-?\d{1,7}", value):
        return _NO_COLOUR
    share = int(value) / 100_000
    part = min(max(share, 0.0), 1.0)
    match change.tag:
        case "a:lumMod" | "a:lumOff":
            red, green, blue = (int(colour[i : i + 2], 16) / 255 for i in (0, 2, 4))
            hue, light, strength = colorsys.rgb_to_hls(red, green, blue)
            light = light * share if change.tag == "a:lumMod" else light + share
            light = min(max(light, 0.0), 1.0)
            mixed = colorsys.hls_to_rgb(hue, light, strength)
            return "".join(f"{round(one * 255):02X}" for one in mixed)
        case "a:tint" | "a:alpha":
            return _mixed(_WHITE, colour, part)
        case "a:shade":
            return _mixed(_BLACK, colour, part)
        case "a:satMod" | "a:satOff" | "a:hueMod" | "a:hueOff":
            return colour  # White and black stay what they are.
        case _:
            return _NO_COLOUR


def _drawn_colour(holder: Element, colours: _Colours) -> str:
    """Return the colour in an element of a drawing, or `_NO_COLOUR` if nobody works it out."""
    one = next(iter(holder), None)
    if one is None:
        return _NO_COLOUR
    name = one.get("val", "")
    match one.tag:
        case "a:srgbClr":
            colour = name
        case "a:sysClr":
            colour = _of_system(one)
        case "a:schemeClr":
            colour = colours.get(_IN_SHAPES.get(name, name), "")
        case "a:prstClr":
            colour = {"white": _WHITE, "black": _BLACK}.get(name, "")
        case _:
            colour = ""
    colour = colour if _COLOUR_RE.fullmatch(colour) else _NO_COLOUR
    for change in one:
        colour = _changed(colour, change)
    return colour


def _blend(fill: Element, colours: _Colours) -> str:
    """Return the one colour of a blend, or `_SOME_FILL` if it goes from one to another."""
    stated = _find(fill, "a:gsLst")
    stops = [_drawn_colour(stop, colours) for stop in (stated if stated is not None else ())]
    if not stops or _NO_COLOUR in stops:
        return _NO_COLOUR
    return stops[0] if all(_is_near(stops[0], stop) for stop in stops) else _SOME_FILL


_Place = tuple[int, int, int, int]
"""The left, upper, right and lower edge of a shape, in the measure of its group."""


def _place_of(properties: Element | None) -> _Place | None:
    """Return the place of a shape, or None if it is turned or not stated."""
    frame = _find(properties, "a:xfrm")
    start, size = _find(frame, "a:off"), _find(frame, "a:ext")
    if frame is None or start is None or size is None or frame.get("rot", "0") != "0":
        return None
    stated = start.get("x", ""), start.get("y", ""), size.get("cx", ""), size.get("cy", "")
    if not all(re.fullmatch(r"-?\d{1,12}", one) for one in stated):
        return None
    x, y, wide, high = map(int, stated)
    return x, y, x + wide, y + high


def _look_below(place: _Place | None, below: list[tuple[_Place | None, str]]) -> _Look:
    """Return the background of a box without a fill: that of the shape in the group that it lies on."""
    grounds: list[str] = []
    for other, fill in reversed(below[-_MOST_SHAPES_BELOW:] if place else []):
        if place is None or other is None:
            grounds.append(fill)
        elif (
            other[0] < place[2]
            and place[0] < other[2]
            and other[1] < place[3]
            and place[1] < other[3]
        ):
            grounds.append(fill)
            left, top, right, bottom = place
            if other[0] <= left and other[1] <= top and right <= other[2] and bottom <= other[3]:
                return {"fill": _joined(grounds)}
    return {"fill": _joined([*grounds, _WHITE])} if grounds else {}


def _look_of_shape(shape: Element, colours: _Colours) -> _Look:
    """Return the background of a text box, which lies on the page and not on a cell."""
    if shape.tag != "wps:wsp":
        colour = shape.get("fillcolor", "white").lower()
        is_plain = colour.startswith(("white", "#fff", "window"))
        is_filled = shape.get("filled", "t").lower() not in {"f", "false"} and not is_plain
        return {"fill": _SOME_FILL} if is_filled else {}
    own = shape.find("wps:spPr")
    for one in own if own is not None else ():
        match one.tag:
            case "a:noFill":
                return {}
            case "a:solidFill":
                return {"fill": _drawn_colour(one, colours)}
            case "a:gradFill":
                return {"fill": _blend(one, colours)}
            case "a:blipFill" | "a:pattFill":
                return {"fill": _SOME_FILL}
            case "a:grpFill":
                return {"fill": _NO_COLOUR}
            case _:
                pass
    of_style = _find(shape, "wps:style", "a:fillRef")
    if of_style is None or of_style.get("idx") == "0":
        return {}
    return {"fill": _drawn_colour(of_style, colours)}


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
    """Mark the short lines in larger or bold letters, if the file names only its title by a style.

    Many people write a heading this way. A bold line has to stand right above a text or a table that is
    not bold, because a letterhead and a signature also have bold lines.
    """
    rows = [block for block in blocks if isinstance(block, Row) and not block.is_title]
    if not rows or any(row.heading for row in rows):
        return
    titles = (i for i, block in enumerate(blocks) if isinstance(block, Row) and block.is_title)
    start = next(titles, -1) + 1
    letters = Counter[tuple[float, bool]]()
    for row in rows:
        letters[row.size, row.is_bold] += len(row.text)
    # `most_common` would load a module at its first call, and behind the lock no file opens.
    usual_size, is_usually_bold = max(letters, key=letters.__getitem__)
    for block, below in zip(blocks[start:], [*blocks[start + 1 :], None], strict=True):
        if not isinstance(block, Row) or block.is_title or len(block.text) > _LONGEST_HEADING:
            continue
        if _NO_HEADING_RE.search(block.text.strip()):
            continue
        is_above_text = below is not None and not (isinstance(below, Row) and below.is_bold)
        if block.size >= _LARGE_LETTERS * usual_size:
            block.heading = 1
        elif block.is_bold and not is_usually_bold and is_above_text:
            block.heading = 2


def _words_in(element: Element) -> list[str]:
    """Return all words that an element states, whether they are seen or not."""
    letters: list[str] = []
    for one in element.iter():
        if one.tag in _LETTERS:
            letters.append(one.text or "")
        elif one.tag in {"w:p", "w:tab", "w:br"}:
            letters.append(" ")
    return _WORD_RE.findall("".join(letters))


def _count_beyond(stated: list[str], shown: list[str]) -> int:
    """Count the words between the first and the last that differ from those that are shown."""
    most = min(len(stated), len(shown))
    before = next((i for i in range(most) if stated[i] != shown[i]), most)
    most -= before
    after = next((i for i in range(most) if stated[-1 - i] != shown[-1 - i]), most)
    return len(stated) - before - after


def _has_picture(element: Element) -> bool:
    return any(one.tag in _PICTURES for one in element.iter())


def _is_switched_off(drawing: Element) -> bool:
    """Tell whether a drawing, or a part of one, is marked as not shown."""
    about = _find(drawing, "pic:nvPicPr", "pic:cNvPr")
    stated = [about, *(one for one in drawing if one.tag in _ABOUT_A_DRAWING)]
    return any(one is not None and one.get("hidden") in {"1", "true", "on"} for one in stated) or (
        drawing.tag.startswith("v:")
        and bool(re.search(r"(?i)visibility:\s*hidden|display:\s*none", drawing.get("style", "")))
    )


def _is_floating(drawing: Element) -> bool:
    """Tell whether only the anchor of a drawing stands in the text, where nobody sees it."""
    return drawing.find("wp:anchor") is not None or any(
        re.search(r"position:\s*absolute", shape.get("style", "")) for shape in drawing
    )


def _choice_of(mark: Element) -> str:
    """Return what an old form field shows: the chosen entry of a list, or a box with a tick."""
    entries = _find(mark, "w:ffData", "w:ddList")
    if entries is not None:
        names = [_value(one) for one in entries.findall("w:listEntry")]
        stated = [entries.find(tag) for tag in ("w:result", "w:default")]
        number = _count(next((one for one in stated if one is not None), None), least=0)
        return names[number].translate(_SPACES) if number < len(names) else _NO_LETTER
    box = _find(mark, "w:ffData", "w:checkBox")
    if box is None:
        return ""
    checked = box.find("w:checked")
    return "☒" if _is_on(box.find("w:default") if checked is None else checked) else "☐"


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
        self._settings = self._only("settings")
        self._colours = _colours_of(self._only("theme"), self._settings)
        self._styles = _Styles(self._only("styles"), self._colours)
        self._body = self._package.part(name)
        self._is_in_code: list[bool] = []
        """For each open field, whether its code or that of one around it goes on. That is not shown."""
        self._notes: dict[str, list[str]] = {"footnote": [], "endnote": []}
        self.hidden_words = 0
        self.pictures = 0

    def _only(self, kind: str) -> Element | None:
        """Return the part of a kind that a file has once, if it is there."""
        names = [part for what, part in self._relations.values() if what == kind]
        if len(names) > 1:
            raise _refused()
        return self._package.part(names[0]) if names else None

    def _leave_out(self, element: Element) -> None:
        self.hidden_words += len(_words_in(element))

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
        has_even = _is_on(_find(self._settings, "w:evenAndOddHeaders"))
        order = {"first": 0, "default": 1, "even": 2}
        shown: dict[str, bool] = {}
        """Each part that a page shows, and whether it is a header of the first section."""
        left_out: set[str] = set()
        for number, section in enumerate(self._body.iter("w:sectPr")):
            is_used = {"first": _is_on(section.find("w:titlePg")), "even": has_even}
            used = [one for one in section if one.tag in {"w:headerReference", "w:footerReference"}]
            for one in sorted(used, key=lambda one: order.get(one.get("w:type", ""), 1)):
                kind, name = self._relations.get(one.get("r:id", ""), ("", ""))
                if kind not in {"header", "footer"}:
                    raise _refused()
                if is_used.get(one.get("w:type", ""), True):
                    shown.setdefault(name, number == 0 and one.tag == "w:headerReference")
                else:
                    left_out.add(name)
        first: list[Row | Grid] = []
        others: list[Row | Grid] = []
        known: set[str] = set()
        for name, is_letterhead in shown.items():
            blocks = self._part(self._package.part(name))
            if (stated := repr(blocks)) not in known:
                known.add(stated)
                (first if is_letterhead else others).extend(blocks)
        for name in sorted(left_out - shown.keys()):
            self._leave_out(self._package.part(name))
        return first, others

    # Paragraphs and tables

    def _branch(self, element: Element) -> Element:
        """Return the one branch that Word shows, and count what only another one states."""
        shown = element.find("mc:Fallback")
        for one in element:
            needs = one.get("Requires", "").split()
            if one.tag == "mc:Choice" and needs and all(need in _EXTENSIONS for need in needs):
                shown = one
                break
        if shown is None:
            shown = Element("")
        words, others = _words_in(shown), [one for one in element if one is not shown]
        self.hidden_words += sum(_count_beyond(_words_in(one), words) for one in others)
        self.pictures += not _has_picture(shown) and any(map(_has_picture, others))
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
                case tag if tag.startswith(_NOT_KNOWN):
                    self._leave_out(one)
                case _:
                    self.pictures += one.tag in _PICTURES
                    found += self._blocks(one, around)
        return found

    def _paragraph(self, element: Element, around: _Look) -> list[Row | Grid]:
        own = element.find("w:pPr")
        style = _find(own, "w:pStyle")
        of_style = self._styles.of_paragraph(style)
        ground = self._styles.defaults | around
        of_style = self._styles.added(ground, of_style)
        look = _laid_on(ground, of_style | _look_of(own, self._colours))
        line = _Line(look)
        self._read(element, line)
        rows = kept_turned("".join(line.letters).split("\n"))
        size = min((size for size, _ in line.prints), default=0.0)
        is_bold = all(is_bold for _, is_bold in line.prints)
        heading = look.get("heading")
        is_title = heading == 1 and look.get("is_title", False)
        printed = [
            Row(row, heading, size, is_bold, is_title)
            for row in rows
            if row.strip(TURNED + TURNED_BACK).strip()
        ]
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
            else:
                self._leave_out(one)

    def _table(self, element: Element, around: _Look) -> list[Row | Grid]:
        own = element.find("w:tblPr")
        style, switches = _find(own, "w:tblStyle"), _find(own, "w:tblLook")
        ground = _laid_on(around, _look_of(own, self._colours))
        cells: list[tuple[Cell, list[Row | Grid]]] = []
        merged: dict[int, Cell] = {}
        widths: set[int] = set()
        rows = list(self._below(element, "w:tr"))
        for number, row in enumerate(rows):
            column = _count(_find(row, "w:trPr", "w:gridBefore"), least=0)
            ones = list(self._below(row, "w:tc"))
            for place, one in enumerate(ones):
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
                    parts = _parts_at(switches, number, len(rows), place, len(ones))
                    look = self._styles.look_of_cell(style, parts, ground["fill"] or _WHITE)
                    look |= _look_of(one.find("w:tcPr"), self._colours)
                    cells.append((cell, self._blocks(one, _laid_on(ground, look))))
                column += width
            widths.add(column + _count(_find(row, "w:trPr", "w:gridAfter"), least=0))
            if len(cells) > MAX_CELLS:
                raise _too_large()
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
            case _ if _is_switched_off(one):
                self._leave_out(one)
            case "mc:AlternateContent":
                self._read(self._branch(one), line)
            case "w:txbxContent":
                line.boxes += self._blocks(one, line.around_box)
            case "wpg:wgp" | "wpg:grpSp" | "wpc:wpc":
                self._group(one, line)
            case "wps:wsp" | "v:shape" | "v:rect" | "v:roundrect" | "v:oval":
                self._shape(one, _look_of_shape(one, self._colours), line)
            case "w:bdo" if _value(one) == "rtl":
                line.letters.append(TURNED)
                self._read(one, line)
                line.letters.append(TURNED_BACK)
            case "w:drawing" | "w:pict" | "w:object" | "m:oMath":
                self.pictures += one.tag in _PICTURES
                self._read(one, line)
                if not _is_floating(one):
                    self._say("\t", line.look, line)
            case tag if tag.startswith(_NOT_KNOWN):
                self._leave_out(one)
            case _:
                self.pictures += one.tag in _PICTURES
                self._read(one, line)

    def _shape(self, shape: Element, look: _Look, line: _Line) -> None:
        outer, line.around_box = line.around_box, look
        self._read(shape, line)
        line.around_box = outer

    def _group(self, group: Element, line: _Line) -> None:
        """Read shapes with one measure, where it is known which one lies on another one."""
        below: list[tuple[_Place | None, str]] = []
        for one in group:
            place = _place_of(one.find("wps:spPr" if one.tag == "wps:wsp" else "pic:spPr"))
            is_shown = not _is_switched_off(one)
            if one.tag == "wps:wsp" and is_shown:
                own = _look_of_shape(one, self._colours)
                self._shape(one, own or _look_below(place, below), line)
                if own:
                    below.append((place, own["fill"]))
            else:
                self._read_one(one, line)
                if one.tag == "pic:pic" and is_shown:
                    below.append((place, _SOME_FILL))

    def _run(self, element: Element, line: _Line) -> None:
        own = element.find("w:rPr")
        style = _find(own, "w:rStyle")
        of_style = self._styles.added(line.look, self._styles.of_letters(style))
        look = _laid_on(line.look, of_style | _look_of(own, self._colours))
        if look.get("is_hidden"):
            self._leave_out(element)
            for mark in element.iter("w:fldChar"):
                self._field(mark.get("w:fldCharType", ""))
        else:
            self._content(element, look, line)

    def _content(self, run: Element, look: _Look, line: _Line) -> None:
        place = look.get("raised", "")
        raised = _RAISED.get(place) or _RAISED.get(look.get("moved", ""), {})
        for one in run:
            match one.tag:
                case "w:t":
                    text = (one.text or "").translate(_SPACES)
                    kept = text if one.get("xml:space") == "preserve" else text.strip(" ")
                    self._say(kept.translate(raised), look, line)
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
                    self._say(_choice_of(one), look, line)
                    self._field(one.get("w:fldCharType", ""))
                case "w:footnoteReference" | "w:endnoteReference":
                    self._notes[one.tag[2:-9]].append(one.get("w:id", ""))
                case _:
                    self._read_one(one, line)

    def _field(self, mark: str) -> None:
        if mark == "begin":
            self._is_in_code.append(True)
        elif mark == "separate" and self._is_in_code:
            self._is_in_code[-1] = self._is_in_code[-2:-1] == [True]
        elif mark == "end" and self._is_in_code:
            self._is_in_code.pop()

    def _say(self, text: str, look: _Look, line: _Line) -> None:
        is_in_code = self._is_in_code[-1:] == [True]
        if not is_in_code and (text in {"\t", "\n"} or _is_seen(look)):
            line.letters.append(text)
            if text.strip():
                line.prints.add(_print_of(look))
        else:
            self.hidden_words += len(_WORD_RE.findall(text))
            if not is_in_code and re.search(r"\s", text):
                line.letters.append("\t")  # Such letters still take their room.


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
