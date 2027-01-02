"""The reader has its own packages, which the workspace does not install.

PYTHONPATH=libs/ssra_documents/src uv run --no-project --with pydantic==2.14.4 \
    --with-requirements services/document-reader/requirements.txt --with pytest==9.2.0 pytest services/document-reader/tests
"""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import onnxruntime  # noqa: F401
    import pypdfium2  # noqa: F401
    import scipy  # noqa: F401
except ImportError:
    collect_ignore_glob = ["test_*.py"]


def _pdf(objects: list[bytes]) -> bytes:
    """Write a PDF file. The first object is the catalogue."""
    out = b"%PDF-1.4\n"
    places = []
    for number, body in enumerate(objects, start=1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start, size = len(out), len(objects) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    out += b"".join(b"%010d 00000 n \n" % place for place in places)
    return out + b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, start)


def form_with(typed: str) -> bytes:
    """Build a PDF form of one page with one field, in which somebody typed this text."""
    font = b"<< /Font << /F1 5 0 R >> >>"
    return _pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [4 0 R] /NeedAppearances true "
            b"/DA (/F1 14 Tf 0 g) /DR %s >> >>" % font,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Annots [4 0 R] "
            b"/Resources %s >>" % font,
            b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (amount) /V (%s) /F 4 /P 3 0 R "
            b"/Rect [200 750 400 780] /DA (/F1 14 Tf 0 g) >>" % typed.encode(),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
    )


def pdf_with(content: bytes, *, turned: int = 0, size: tuple[int, int] = (595, 842)) -> bytes:
    """Build a PDF of one page with this content stream."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Rotate %d /Contents 4 0 R "
        b"/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>"
        % (*size, turned),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
    ]
    return _pdf(objects)


def text_at(x: int, y: int, text: str, *, before: str = "", size: float = 14) -> bytes:
    return f"{before} BT /F1 {size} Tf {x} {y} Td ({text}) Tj ET\n".encode()


_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_ABOUT_WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml"
_SPACES = " ".join(
    f'xmlns:{prefix}="{address}"'
    for prefix, address in {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "r": _OFFICE,
        "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
        "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
        "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
        "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
        "v": "urn:schemas-microsoft-com:vml",
        "x": "http://example.com/unknown",
    }.items()
)
_ROOTS = {"header": "hdr", "footer": "ftr"}


def run(text: str, look: str = "") -> str:
    return f'<w:r><w:rPr>{look}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def paragraph(*runs: str, style: str = "", look: str = "") -> str:
    """Build a paragraph. A run that is no markup is plain text."""
    named = f'<w:pStyle w:val="{style}"/>' if style else ""
    inside = "".join(one if one.startswith("<") else run(one) for one in runs)
    return f"<w:p><w:pPr>{named}{look}</w:pPr>{inside}</w:p>"


def word_table(*rows: list[str], look: str = "") -> str:
    """Build a table. A cell that is no markup is one paragraph, or none if it is empty."""
    cells = [
        "".join(
            f"<w:tc>{cell if cell.startswith('<') else paragraph(cell) if cell else '<w:p/>'}</w:tc>"
            for cell in row
        )
        for row in rows
    ]
    return (
        f"<w:tbl><w:tblPr>{look}</w:tblPr>{''.join(f'<w:tr>{row}</w:tr>' for row in cells)}</w:tbl>"
    )


def zipped(parts: dict[str, str | bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return out.getvalue()


def word_file(
    body: str,
    *,
    relations: str = "",
    content_type: str = f"{_ABOUT_WORD}.document.main+xml",
    more: dict[str, str | bytes] | None = None,
    **parts: str,
) -> bytes:
    """Build a Word file from real parts. `header1="<w:p/>"` adds a part with the relation `header1`."""
    related = "".join(
        f'<Relationship Id="{name}" Type="{_OFFICE}/{name.rstrip("0123456789")}" '
        f'Target="{name}.xml"/>'
        for name in parts
    )
    files: dict[str, str | bytes] = {
        "[Content_Types].xml": f'<Types xmlns="{_PACKAGE}/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{content_type}"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="rId1" '
        f'Type="{_OFFICE}/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels": f'<Relationships xmlns="{_PACKAGE}/relationships">'
        f"{related}{relations}</Relationships>",
        "word/document.xml": f"<w:document {_SPACES}><w:body>{body}</w:body></w:document>",
    }
    for name, content in parts.items():
        root = _ROOTS.get(name.rstrip("0123456789"), name)
        files[f"word/{name}.xml"] = f"<w:{root} {_SPACES}>{content}</w:{root}>"
    return zipped({**files, **(more or {})})


@pytest.fixture(scope="session")
def models_folder() -> Path:
    import os

    folder = os.environ.get("SSRA_DOCUMENT_MODELS_DIR")
    if not folder:
        pytest.skip("SSRA_DOCUMENT_MODELS_DIR names no folder with the models")
    return Path(folder)
