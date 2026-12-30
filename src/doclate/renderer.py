"""Stage 4: Render page HTML/CSS to exact-size PDF and enforce 1:1 page alignment."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path

import weasyprint

from doclate.models import PageInfo, PageRenderResult

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"^\s*```(?:html)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)
_HAS_HTML_TAG_RE = re.compile(r"<html\b", re.IGNORECASE)
_HEAD_OPEN_RE = re.compile(r"<head(?:\s[^>]*)?>", re.IGNORECASE)
_HEAD_CLOSE_RE = re.compile(r"</head>", re.IGNORECASE)


def strip_markdown_fences(raw_html: str) -> str:
    """Remove surrounding markdown code fences if present in model output."""
    match = _CODE_FENCE_RE.match(raw_html)
    return match.group(1).strip() if match else raw_html.strip()


def build_page_document(
    html_content: str,
    shared_css: str,
    width_pt: float,
    height_pt: float,
    tighten_scale: float = 1.0,
) -> str:
    """Assemble a complete HTML document locked to exact source PDF page dimensions.

    ``shared_css`` is injected at the beginning of ``<head>`` so page-specific
    ``<style>`` rules emitted for an individual page can cleanly override defaults
    without being clobbered. Exact ``@page`` size and optional overflow-tightening
    rules are injected at the end of ``<head>``.
    """
    cleaned = strip_markdown_fences(html_content)

    shared_css_block = (
        f"@page {{ size: {width_pt:.2f}pt {height_pt:.2f}pt; margin: 0; }}\n"
        "*, *::before, *::after { box-sizing: border-box; }\n"
        "html, body { margin: 0; padding: 0; }\n"
        f"{shared_css}\n"
    )
    shared_style = f'<style id="doclate-shared-rules">\n{shared_css_block}</style>'

    tighten_css = ""
    if tighten_scale < 1.0:
        pct = tighten_scale * 100.0
        tighten_css = (
            f"\nhtml, body {{ font-size: {pct:.1f}% !important; "
            f"line-height: {max(1.05, 1.25 * tighten_scale):.2f} !important; }}\n"
            "p, li, td, th, div { margin-top: 0.15em; margin-bottom: 0.15em; }\n"
        )

    lock_css_block = (
        f"@page {{ size: {width_pt:.2f}pt {height_pt:.2f}pt; }}\n"
        f"{tighten_css}"
    )
    lock_style = f'<style id="doclate-page-lock">\n{lock_css_block}</style>'

    if _HAS_HTML_TAG_RE.search(cleaned):
        if _HEAD_OPEN_RE.search(cleaned) and _HEAD_CLOSE_RE.search(cleaned):
            with_shared = _HEAD_OPEN_RE.sub(
                lambda m: f"{m.group(0)}\n{shared_style}", cleaned, count=1
            )
            return _HEAD_CLOSE_RE.sub(lambda _: f"{lock_style}\n</head>", with_shared, count=1)
        if _HEAD_CLOSE_RE.search(cleaned):
            return _HEAD_CLOSE_RE.sub(
                lambda _: f"{shared_style}\n{lock_style}\n</head>", cleaned, count=1
            )
        return f"{shared_style}\n{cleaned}\n{lock_style}"

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f"{shared_style}\n"
        f"{lock_style}\n"
        "</head>\n"
        "<body>\n"
        f"{cleaned}\n"
        "</body>\n"
        "</html>\n"
    )


def render_html_to_pdf(html: str, output_pdf: Path) -> int:
    """Render an HTML string to a PDF file and return the rendered page count."""
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    document = weasyprint.HTML(string=html).render()
    document.write_pdf(target=str(output_pdf))
    return len(document.pages)


RefitCallback = Callable[[str, int, int], str]
"""Callback `(current_html, rendered_page_count, attempt) -> updated_html`."""


def render_and_verify_page(
    page: PageInfo,
    raw_html: str,
    shared_css: str,
    html_output_path: Path,
    pdf_output_path: Path,
    max_refit_attempts: int = 3,
    refit_fn: RefitCallback | None = None,
) -> PageRenderResult:
    """Render a page's HTML and verify that it fits strictly on 1 PDF page.

    If the rendered PDF spills onto multiple pages, progressively tightens typography
    and/or invokes ``refit_fn`` up to ``max_refit_attempts`` times.
    """
    current_raw_html = strip_markdown_fences(raw_html)
    tighten_scales = [1.0, 0.94, 0.88, 0.82]

    attempts = 0
    rendered_pages = 0

    for attempt in range(max_refit_attempts + 1):
        attempts = attempt + 1
        scale = tighten_scales[min(attempt, len(tighten_scales) - 1)]

        if attempt > 0 and refit_fn is not None:
            logger.info(
                "Page %d overflowed (%d pages); requesting refit (attempt %d/%d).",
                page.page_number,
                rendered_pages,
                attempt,
                max_refit_attempts,
            )
            current_raw_html = strip_markdown_fences(
                refit_fn(current_raw_html, rendered_pages, attempt)
            )
            scale = (
                1.0
                if attempt == 1
                else tighten_scales[min(attempt - 1, len(tighten_scales) - 1)]
            )
        elif attempt > 0:
            logger.info(
                "Page %d overflowed (%d pages); tightening CSS scale to %.0f%% (attempt %d/%d).",
                page.page_number,
                rendered_pages,
                scale * 100,
                attempt,
                max_refit_attempts,
            )

        full_html = build_page_document(
            html_content=current_raw_html,
            shared_css=shared_css,
            width_pt=page.width_pt,
            height_pt=page.height_pt,
            tighten_scale=scale,
        )
        html_output_path.parent.mkdir(parents=True, exist_ok=True)
        html_output_path.write_text(full_html, encoding="utf-8")

        rendered_pages = render_html_to_pdf(full_html, pdf_output_path)
        if rendered_pages == 1:
            break

    if rendered_pages != 1:
        logger.warning(
            "Page %d still rendered to %d pages after %d attempts.",
            page.page_number,
            rendered_pages,
            attempts,
        )

    return PageRenderResult(
        page_number=page.page_number,
        html_path=html_output_path,
        pdf_path=pdf_output_path,
        rendered_page_count=rendered_pages,
        attempts=attempts,
    )
