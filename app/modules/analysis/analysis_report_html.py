from __future__ import annotations

from html import escape

SECTION_TITLES = (
    ("executive_summary", "Executive summary"),
    ("company_overview", "Company overview"),
    ("competitor_analysis", "Competitor analysis"),
    ("market_positioning", "Market positioning"),
    ("key_differentiators", "Key differentiators"),
    ("strengths_weaknesses", "Strengths and weaknesses"),
    ("opportunities_threats", "Opportunities and threats"),
    ("recommendations", "Recommendations"),
)

COMPARISON_ROWS = (
    ("profile", "Profile"),
    ("target_customer", "Target customer"),
    ("pricing", "Pricing"),
    ("positioning", "Positioning"),
    ("go_to_market", "Go to market"),
)

INK = "#0f172a"        
MUTED = "#64748b"      
ACCENT = "#4338ca"     # headings, links
ACCENT_SOFT = "#eef2ff"  # tinted panels
BORDER = "#e2e8f0"
CARD_BG = "#ffffff"
ZEBRA = "#f8fafc"
HILITE = "#fffbeb"     # the customer's own column

_SUPPORT_LABEL = {
    "sourced": ("Sourced", "#065f46", "#d1fae5"),
    "inferred": ("Inferred", "#92400e", "#fef3c7"),
    "not_found": ("Not found", "#9f1239", "#ffe4e6"),
}


def _badge(support: str) -> str:
    label, fg, bg = _SUPPORT_LABEL.get(support, ("Unknown", "#374151", "#e5e7eb"))
    return (
        f'<span style="font-size:10px;font-weight:700;padding:1px 6px;border-radius:99px;'
        f'background:{bg};color:{fg};white-space:nowrap">{escape(label)}</span>'
    )


def _card(inner: str, *, bg: str = CARD_BG, accent: str = BORDER, pad: str = "14px 16px") -> str:
    """A bordered panel with a coloured left edge.

    Deliberately a plain block div: xhtml2pdf has no flexbox or grid, so the
    same markup has to lay out under both renderers.
    """
    return (
        f'<div style="background:{bg};border:1px solid {BORDER};'
        f'border-left:4px solid {accent};border-radius:8px;padding:{pad};'
        f'margin:0 0 12px">{inner}</div>'
    )


PRIORITY_LABELS = {
    "pricing": "Pricing",
    "features": "Features",
    "positioning": "Positioning",
    "target_customers": "Target customers",
    "go_to_market": "Go to market",
}


def _priority_chips(priorities) -> str:
    """A one-line note naming what the customer asked to be weighted.

    Rendered from the report JSON rather than passed in, so the emailed body,
    the standalone page and the PDF all pick it up from one place. A report
    stored before this field existed simply has no key and renders nothing.
    """
    if not isinstance(priorities, list):
        return ""
    labels = [
        PRIORITY_LABELS.get(str(p), str(p).replace("_", " ").capitalize())
        for p in priorities
        if str(p).strip()
    ]
    if not labels:
        return ""
    chips = "".join(
        f'<span style="display:inline-block;background:{ACCENT_SOFT};color:{ACCENT};'
        f'border:1px solid {ACCENT};border-radius:10px;padding:1px 8px;'
        f'font-size:11px;font-weight:600;margin:0 4px 0 0">{escape(label)}</span>'
        for label in labels
    )
    return (
        f'<div style="margin:0 0 12px;font-size:11px;color:{MUTED}">'
        f'<span style="margin-right:6px">Weighted toward</span>{chips}</div>'
    )


def _heading(text: str, *, size: str = "15px", color: str = ACCENT) -> str:
    return (
        f'<h2 style="font-size:{size};margin:0 0 8px;color:{color};'
        f'letter-spacing:-0.01em">{escape(text)}</h2>'
    )


def _paragraphs(raw: str, *, size: str = "13.5px", color: str = INK) -> str:
    """Split model prose on blank lines so a long section is not one slab."""
    chunks = [c.strip() for c in str(raw).replace("\r\n", "\n").split("\n") if c.strip()]
    if not chunks:
        return ""
    return "".join(
        f'<p style="font-size:{size};line-height:1.6;margin:0 0 8px;color:{color}">'
        f"{escape(c)}</p>"
        for c in chunks
    )


def _claim(claim: dict | None) -> str:
    if not isinstance(claim, dict):
        return f'<em style="color:{MUTED}">not provided</em>'

    support = str(claim.get("support", "inferred"))
    value = str(claim.get("value", "")).strip() or "not published"

    body = escape(value)
    if support == "not_found":
        body = f'<em style="color:{MUTED}">{body}</em>'

    urls = [u for u in (claim.get("source_urls") or []) if isinstance(u, str)]
    cites = ""
    if urls:
        links = " ".join(
            f'<a href="{escape(u, quote=True)}" style="color:{ACCENT}">[{i}]</a>'
            for i, u in enumerate(urls, 1)
        )
        cites = f'<div style="margin-top:3px;font-size:10px">{links}</div>'

    return f'<div style="margin-bottom:3px">{body}</div>{_badge(support)}{cites}'


def _comparison_table(entries: list) -> str:
    valid = [e for e in entries if isinstance(e, dict)]
    if not valid:
        return ""

    own = [str(e.get("role", "")).lower() == "customer" for e in valid]

    heads = ""
    for e, is_own in zip(valid, own):
        role = str(e.get("role", "")) or "competitor"
        tag = "Your company" if is_own else role
        bg = HILITE if is_own else ACCENT_SOFT
        heads += (
            f'<th style="text-align:left;padding:9px 10px;background:{bg};'
            f'border-bottom:2px solid {BORDER};font-size:12.5px;color:{INK}">'
            f'{escape(str(e.get("name", "—")))}'
            f'<div style="font-weight:600;color:{MUTED};font-size:9.5px;'
            f'text-transform:uppercase;letter-spacing:0.06em;margin-top:2px">'
            f"{escape(tag)}</div></th>"
        )

    def row(title: str, cells: str, idx: int) -> str:
        stripe = ZEBRA if idx % 2 else CARD_BG
        return (
            f'<tr><th scope="row" style="text-align:left;padding:8px 10px;'
            f'background:{stripe};border-bottom:1px solid {BORDER};font-size:11.5px;'
            f'color:{MUTED};font-weight:700;text-transform:uppercase;'
            f'letter-spacing:0.02em;vertical-align:top;word-wrap:normal">'
            f'{escape(title)}</th>{cells}</tr>'
        )

    rows = []
    idx = 0
    for key, title in COMPARISON_ROWS:
        cells = ""
        for e, is_own in zip(valid, own):
            bg = HILITE if is_own else (ZEBRA if idx % 2 else CARD_BG)
            cells += (
                f'<td style="padding:8px 10px;background:{bg};'
                f'border-bottom:1px solid {BORDER};font-size:12px;'
                f'vertical-align:top;color:{INK}">{_claim(e.get(key))}</td>'
            )
        rows.append(row(title, cells, idx))
        idx += 1

    for key, title in (("key_features", "Key features"), ("strengths", "Strengths"), ("weaknesses", "Weaknesses")):
        cells = ""
        for e, is_own in zip(valid, own):
            items = e.get(key) or []
            if key == "key_features":
                rendered = "".join(
                    f'<li style="margin-bottom:4px">{_claim(c)}</li>'
                    for c in items
                    if isinstance(c, dict)
                )
            else:
                rendered = "".join(
                    f'<li style="margin-bottom:2px">{escape(str(s))}</li>'
                    for s in items
                    if isinstance(s, str)
                )
            inner = (
                f'<ul style="margin:0;padding-left:15px;font-size:12px">{rendered}</ul>'
                if rendered
                else f'<em style="color:{MUTED};font-size:12px">none recorded</em>'
            )
            bg = HILITE if is_own else (ZEBRA if idx % 2 else CARD_BG)
            cells += (
                f'<td style="padding:8px 10px;background:{bg};'
                f'border-bottom:1px solid {BORDER};vertical-align:top;'
                f'color:{INK}">{inner}</td>'
            )
        rows.append(row(title, cells, idx))
        idx += 1

    legend = (
        f'<p style="font-size:11px;color:{MUTED};margin:10px 0 0;line-height:1.5">'
        "Every factual cell carries how well the research supports it. "
        f'<strong style="color:#065f46">Sourced</strong> means it was found on a cited page; '
        f'<strong style="color:#92400e">Inferred</strong> is the model\'s reading of the evidence; '
        f'<strong style="color:#9f1239">Not found</strong> means the research could not establish it. '
        "Strengths and weaknesses are interpretation and carry no source marker.</p>"
    )

    return _card(
        _heading("Side-by-side comparison")
        + '<table style="width:100%;border-collapse:collapse">'
        + f'<thead><tr><th style="background:{ACCENT_SOFT};'
        + f'border-bottom:2px solid {BORDER};width:17%"></th>{heads}</tr></thead>'
        + f'<tbody>{"".join(rows)}</tbody></table>'
        + legend,
        accent=ACCENT,
    )


def _sources_list(sources: list) -> str:
    valid = [s for s in sources if isinstance(s, dict) and s.get("url")]
    if not valid:
        return ""
    items = "".join(
        f'<li style="margin-bottom:6px;font-size:12px;line-height:1.5">'
        f'<a href="{escape(str(s["url"]), quote=True)}" '
        f'style="color:{ACCENT};font-weight:600;text-decoration:none">'
        f'{escape(str(s.get("title") or s["url"]))}</a>'
        f'<div style="color:{MUTED};font-size:10.5px;word-wrap:break-word">'
        f'{escape(str(s["url"]))}'
        + (
            f' · retrieved {escape(str(s["retrieved_at"]))}'
            if s.get("retrieved_at")
            else ""
        )
        + "</div></li>"
        for s in valid
    )
    count = f"{len(valid)} source{'' if len(valid) == 1 else 's'}"
    return _card(
        _heading("Sources")
        + f'<p style="font-size:11px;color:{MUTED};margin:-4px 0 8px">{count} retrieved</p>'
        + f'<ol style="padding-left:18px;margin:0;color:{INK}">{items}</ol>',
        accent=MUTED,
    )


_EMAIL_WRAPPER = (
    "font-family:system-ui,-apple-system,sans-serif;"
    "line-height:1.6;color:#13151a;max-width:860px"
)
_PRINT_WRAPPER = "font-family:DejaVuSans;line-height:1.45;color:#13151a"

_EMAIL_HEADING = '<h1 style="font-size:22px;margin:0 0 18px">Competitive analysis report</h1>'


def _render_body(
    report_json: dict,
    sources: list | None,
    wrapper_style: str,
    heading_html: str,
) -> str:
    """Shared body for every output format.

    Everything interpolated here originated on third-party web pages and passed
    through a model, so every value is escaped.
    """
    if not isinstance(report_json, dict):
        report_json = {}

    parts = [f'<div style="{wrapper_style}">']
    parts.append(heading_html)
    parts.append(_priority_chips(report_json.get("analysis_priorities")))

    for key, title in SECTION_TITLES:
        raw = report_json.get(key)
        if raw is None:
            continue
        if key == "executive_summary":
            parts.append(
                _card(
                    f'<div style="font-size:10px;font-weight:700;color:{ACCENT};'
                    f'text-transform:uppercase;letter-spacing:0.08em;margin-bottom:6px">'
                    f"{escape(title)}</div>"
                    + _paragraphs(raw, size="15px"),
                    bg=ACCENT_SOFT,
                    accent=ACCENT,
                    pad="16px 18px",
                )
            )
        elif key == "recommendations":
            parts.append(
                _card(
                    _heading(title, color="#065f46")
                    + _paragraphs(raw, size="13.5px"),
                    bg="#ecfdf5",
                    accent="#059669",
                )
            )
        else:
            parts.append(_card(_heading(title) + _paragraphs(raw)))

    comparison = report_json.get("comparison")
    if isinstance(comparison, list):
        parts.append(_comparison_table(comparison))

    if sources:
        parts.append(_sources_list(sources))

    parts.append("</div>")
    return "".join(parts)


def render_report_html(report_json: dict, sources: list | None = None) -> str:
    """Render stored report JSON as an HTML fragment, for the emailed body.

    Output is deliberately a bare `<div>` of inline-styled markup: that is what
    mail clients render reliably. For a standalone page or a PDF, use
    `render_report_document`.
    """
    return _render_body(report_json, sources, _EMAIL_WRAPPER, _EMAIL_HEADING)


def _title_block(title: str, subtitle: str | None, *, for_pdf: bool) -> str:
    """Heading used by the standalone page and the PDF.

    Both values are customer- or model-supplied, so both are escaped.
    """
    size = "19px" if for_pdf else "23px"
    inner = [
        f'<div style="font-size:9.5px;font-weight:700;color:{ACCENT};'
        f'text-transform:uppercase;letter-spacing:0.12em;margin-bottom:4px">'
        "Competitive analysis report</div>"
    ]
    if title:
        inner.append(
            f'<h1 style="font-size:{size};margin:0;color:{INK};'
            f'letter-spacing:-0.02em">{escape(title)}</h1>'
        )
    else:
        inner.append(
            f'<h1 style="font-size:{size};margin:0;color:{INK}">Report</h1>'
        )
    if subtitle:
        inner.append(
            f'<p style="font-size:12px;margin:5px 0 0;color:{MUTED}">'
            f"{escape(subtitle)}</p>"
        )
    inner.append(
        f'<p style="font-size:10.5px;margin:10px 0 0;color:{MUTED};line-height:1.7">'
        "Each comparison cell is labelled "
        + _badge("sourced")
        + " when a retrieved page supports it, "
        + _badge("inferred")
        + " when the model reasoned beyond the evidence, or "
        + _badge("not_found")
        + " when nothing was found."
        "</p>"
    )
    return _card("".join(inner), accent=ACCENT, pad="16px 18px")


_PRINT_CSS = """
@page {
  size: a4 portrait;
  margin: 18mm 16mm 20mm 16mm;
  @frame footer {
    -pdf-frame-content: reportFooter;
    bottom: 10mm;
    margin-left: 16mm;
    margin-right: 16mm;
    height: 8mm;
  }
}
body { font-family: DejaVuSans; font-size: 11px; color: #0f172a; }
h1, h2 { font-family: DejaVuSans; }
/* No -pdf-keep-in-frame-mode here: shrink-to-fit stops xhtml2pdf repeating
   a <thead> across page breaks, and a comparison table whose header only
   appears on the first page is unreadable. One extra page is the cheaper
   price. The table is sized to fit A4 width instead. */
table { font-size: 10px; }
/* Only td. On a th it chopped the row labels mid-word ("WEAKNES SES"),
   because they are short enough to fit once they are allowed to stay whole. */
td { word-wrap: break-word; }
/* A card split across a page break loses its border and reads as two
   fragments, so keep each one whole where it fits. */
.card { -pdf-keep-with-next: false; }
#reportFooter { font-family: DejaVuSans; font-size: 9px; color: #94a3b8; text-align: center; }
"""

_SCREEN_CSS = """
body { margin: 0; background: #f1f5f9; -webkit-font-smoothing: antialiased; }
main { margin: 0 auto; padding: 28px 20px 64px; max-width: 920px; }
a:hover { text-decoration: underline !important; }
/* Cards are inline-styled so the emailed body keeps them; these only add the
   depth a screen can show and a mail client would drop anyway. */
main > div > div { box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05); }
@media print {
  body { background: #fff; }
  main { padding: 0; max-width: none; }
  main > div > div { box-shadow: none; page-break-inside: avoid; }
}
@media (max-width: 640px) {
  main { padding: 14px 10px 40px; }
  table { font-size: 11px; }
}
"""


def render_report_document(
    report_json: dict,
    sources: list | None = None,
    *,
    title: str = "",
    subtitle: str | None = None,
    for_pdf: bool = False,
    extra_css: str = "",
) -> str:
    """Wrap the report body in a complete HTML document.

    `for_pdf` swaps the screen stylesheet for print rules and the PDF font, and
    adds the page-number frame. Both modes share one body, so the page a
    customer opens and the PDF they download cannot drift apart.

    `extra_css` is prepended to the stylesheet. The PDF renderer uses it to
    declare @font-face rules, because the font files live next to that module
    and this one has no business knowing paths on disk.
    """
    wrapper = _PRINT_WRAPPER if for_pdf else _EMAIL_WRAPPER
    heading = _title_block(title, subtitle, for_pdf=for_pdf)
    body = _render_body(report_json, sources, wrapper, heading)
    css = (extra_css or "") + (_PRINT_CSS if for_pdf else _SCREEN_CSS)
    doc_title = escape(f"Competitive analysis — {title}" if title else "Competitive analysis")

    footer = (
        '<div id="reportFooter">Page <pdf:pagenumber> of <pdf:pagecount></div>'
        if for_pdf
        else ""
    )
    open_tag = "<body>" if for_pdf else "<body><main>"
    close_tag = "</body>" if for_pdf else "</main></body>"

    return (
        "<!DOCTYPE html>"
        '<html lang="en"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{doc_title}</title>"
        f"<style>{css}</style>"
        "</head>"
        f"{open_tag}{body}{footer}{close_tag}"
        "</html>"
    )
