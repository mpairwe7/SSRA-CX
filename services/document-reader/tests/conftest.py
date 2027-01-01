"""The reader has its own packages, which the workspace does not install.

PYTHONPATH=libs/ssra_documents/src uv run --no-project --with pydantic==2.14.4 \
    --with-requirements services/document-reader/requirements.txt --with pytest==9.2.0 pytest services/document-reader/tests
"""

from __future__ import annotations

import sys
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


@pytest.fixture(scope="session")
def models_folder() -> Path:
    import os

    folder = os.environ.get("SSRA_DOCUMENT_MODELS_DIR")
    if not folder:
        pytest.skip("SSRA_DOCUMENT_MODELS_DIR names no folder with the models")
    return Path(folder)
