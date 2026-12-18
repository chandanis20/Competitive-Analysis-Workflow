"""HTML -> PDF, in process.

The conversion runs inside the API worker: no browser binary, no subprocess and
no system libraries, so the behaviour on a Windows host and in `python:3.14-slim`
is the same code path.

Font note: reportlab's built-in Type1 faces are Latin-1, and its bundled Vera
TTFs have no U+20B9, so a report quoting Indian pricing would draw a black box
where the rupee sign belongs. A Unicode face is therefore vendored beside this
module and registered on first use.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from app.modules.analysis.analysis_report_html import render_report_document

logger = logging.getLogger(__name__)

FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"
FONT_FAMILY = "DejaVuSans"


class ReportRenderError(RuntimeError):
    """Raised when the PDF could not be produced at all."""


def _font_face_css() -> str:
    """@font-face rules so xhtml2pdf's CSS layer knows the family.

    Registering with reportlab alone is not enough: xhtml2pdf resolves
    font-family through its own stylesheet, and silently substitutes Helvetica
    for a name it has not seen declared here.
    """
    regular = (FONT_DIR / "DejaVuSans.ttf").as_posix()
    bold = (FONT_DIR / "DejaVuSans-Bold.ttf").as_posix()
    return (
        f"@font-face {{ font-family: {FONT_FAMILY}; src: url('{regular}'); }}"
        f"@font-face {{ font-family: {FONT_FAMILY}; src: url('{bold}');"
        f" font-weight: bold; }}"
    )


@lru_cache(maxsize=1)
def _register_fonts() -> bool:
    """Check the vendored faces are present and usable, once per process.

    Returns False rather than raising: a report with one wrong glyph is worth
    far more than no report at all, so the caller falls back to Helvetica.
    """
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.fonts import addMapping

        pdfmetrics.registerFont(TTFont(FONT_FAMILY, str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(
            TTFont(f"{FONT_FAMILY}-Bold", str(FONT_DIR / "DejaVuSans-Bold.ttf"))
        )
        # normal, bold, italic, bold-italic -> the two faces we ship
        addMapping(FONT_FAMILY, 0, 0, FONT_FAMILY)
        addMapping(FONT_FAMILY, 1, 0, f"{FONT_FAMILY}-Bold")
        addMapping(FONT_FAMILY, 0, 1, FONT_FAMILY)
        addMapping(FONT_FAMILY, 1, 1, f"{FONT_FAMILY}-Bold")
        return True
    except Exception as exc:  # pragma: no cover - depends on the install
        logger.warning(
            "pdf_font_registration_failed falling back to Helvetica error=%s", exc
        )
        return False


def render_report_pdf(
    report_json: dict,
    sources: list | None = None,
    *,
    title: str = "",
    subtitle: str | None = None,
) -> bytes:
    """Render stored report JSON as an A4 PDF.

    Goes through the same HTML body the email uses, so the two can never drift.
    """
    try:
        from xhtml2pdf import pisa
    except ImportError as exc:  # pragma: no cover - dependency is pinned
        raise ReportRenderError("PDF support is not installed") from exc

    embedded = _register_fonts()
    html = render_report_document(
        report_json,
        sources,
        title=title,
        subtitle=subtitle,
        for_pdf=True,
        extra_css=_font_face_css() if embedded else "",
    )
    if not embedded:
        html = html.replace("DejaVuSans", "Helvetica")


    logging.getLogger("xhtml2pdf").setLevel(logging.ERROR)

    buffer = BytesIO()
    try:
        result = pisa.CreatePDF(html, dest=buffer, encoding="utf-8")
    except Exception as exc:
        raise ReportRenderError(f"PDF conversion failed: {exc}") from exc

    if result.err:
        raise ReportRenderError(f"PDF conversion reported {result.err} error(s)")

    data = buffer.getvalue()
    if not data.startswith(b"%PDF-"):
        raise ReportRenderError("PDF conversion produced no document")
    return data
