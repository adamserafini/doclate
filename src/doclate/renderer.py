"""Stage 4: Render page HTML/CSS to exact-size PDF and enforce 1:1 page alignment."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import weasyprint
from weasyprint.formatting_structure import boxes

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


_WEASYPRINT_LOCK = threading.Lock()
_PX_TO_PT = 72.0 / 96.0
_MIN_FOOTER_GAP_PX = 6.0  # ~4.5pt minimum clearance above the running footer


@dataclass(frozen=True)
class LayoutCheck:
    """Geometry and pagination check for a rendered WeasyPrint document."""

    rendered_page_count: int
    overflow_reason: str = ""

    @property
    def ok(self) -> bool:
        return self.rendered_page_count == 1 and not self.overflow_reason


def _iter_boxes(root_box: object, seen: set[int] | None = None):
    """Yield a WeasyPrint box and all of its descendants (including positioned boxes)."""
    if seen is None:
        seen = set()
    box_id = id(root_box)
    if box_id in seen:
        return
    seen.add(box_id)
    yield root_box
    inner = getattr(root_box, "_box", None)
    if inner is not None:
        yield from _iter_boxes(inner, seen)
    for child in getattr(root_box, "children", ()):
        yield from _iter_boxes(child, seen)


def inspect_rendered_layout(
    document: weasyprint.Document,
    min_footer_gap_px: float = _MIN_FOOTER_GAP_PX,
) -> LayoutCheck:
    """Check whether a rendered WeasyPrint document fits cleanly on 1 page.

    Detects:
    - Multi-page pagination spill (`len(document.pages) > 1`)
    - Visual content extending past the bottom edge of page 1
    - Non-footer content overlapping or encroaching on a bottom footer block
    """
    page_count = len(document.pages)
    if page_count != 1:
        return LayoutCheck(
            rendered_page_count=page_count,
            overflow_reason=f"spilled onto {page_count} rendered pages instead of 1",
        )

    page = document.pages[0]
    page_box = getattr(page, "_page_box", None)
    if page_box is None:
        return LayoutCheck(rendered_page_count=1)

    # Find the bottom-most footer block in the lower half of the page, if present.
    footer_candidates: list[boxes.BlockBox] = []
    for box in _iter_boxes(page_box):
        if not isinstance(box, boxes.BlockBox):
            continue
        el = getattr(box, "element", None)
        if el is None:
            continue
        tag = el.tag.lower() if isinstance(el.tag, str) else ""
        cls = str(el.get("class", "")).lower()
        el_id = str(el.get("id", "")).lower()
        if (
            ("footer" in cls or "footer" in el_id or tag == "footer")
            and box.border_box_y() > page.height * 0.5
        ):
            footer_candidates.append(box)

    footer_box = max(footer_candidates, key=lambda b: b.border_box_y(), default=None)
    footer_ids: set[int] = set()
    footer_top: float | None = None
    if footer_box is not None:
        footer_top = footer_box.border_box_y()
        for fbox in _iter_boxes(footer_box):
            footer_ids.add(id(fbox))

    max_content_y = 0.0
    max_any_y = 0.0
    visual_leaf_types = (boxes.LineBox, boxes.TextBox, boxes.ReplacedBox, boxes.TableRowBox)

    for box in _iter_boxes(page_box):
        if not isinstance(box, visual_leaf_types):
            continue
        y2 = box.border_box_y() + box.border_height()
        if y2 > max_any_y:
            max_any_y = y2
        if id(box) not in footer_ids and y2 > max_content_y:
            max_content_y = y2

    page_overflow_px = max_any_y - page.height
    if page_overflow_px > 1.0:
        overflow_pt = page_overflow_px * _PX_TO_PT
        return LayoutCheck(
            rendered_page_count=1,
            overflow_reason=(
                f"content extended {overflow_pt:.1f}pt past the bottom edge of the page"
            ),
        )

    if footer_top is not None:
        gap_px = footer_top - max_content_y
        if gap_px < min_footer_gap_px:
            overlap_pt = max(0.0, -gap_px) * _PX_TO_PT
            if gap_px < 0:
                reason = (
                    f"body content overlapped the running footer by {overlap_pt:.1f}pt"
                )
            else:
                clearance_pt = gap_px * _PX_TO_PT
                reason = (
                    f"body content came within {clearance_pt:.1f}pt of the running footer "
                    f"(minimum clearance is {min_footer_gap_px * _PX_TO_PT:.1f}pt)"
                )
            return LayoutCheck(rendered_page_count=1, overflow_reason=reason)

    return LayoutCheck(rendered_page_count=1)


def render_html_to_pdf_with_check(html: str, output_pdf: Path) -> LayoutCheck:
    """Render an HTML string to a PDF file and run pagination + geometry checks."""
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    # Serialize native Pango/Cairo/Fontconfig rendering for thread safety.
    with _WEASYPRINT_LOCK:
        document = weasyprint.HTML(string=html).render()
        layout_check = inspect_rendered_layout(document)
        document.write_pdf(target=str(output_pdf))
        return layout_check


def render_html_to_pdf(html: str, output_pdf: Path) -> int:
    """Render an HTML string to a PDF file and return the rendered page count."""
    return render_html_to_pdf_with_check(html, output_pdf).rendered_page_count


RefitCallback = Callable[[str, int, int, str], str]
"""Callback `(current_html, rendered_page_count, attempt, overflow_reason) -> updated_html`."""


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

    If the rendered PDF spills onto multiple pages, extends past the page bottom,
    or collides with the running footer, progressively tightens typography and/or
    invokes ``refit_fn`` up to ``max_refit_attempts`` times.
    """
    current_raw_html = strip_markdown_fences(raw_html)
    tighten_scales = [1.0, 0.94, 0.88, 0.82]

    attempts = 0
    layout_check = LayoutCheck(rendered_page_count=0)

    for attempt in range(max_refit_attempts + 1):
        attempts = attempt + 1
        scale = tighten_scales[min(attempt, len(tighten_scales) - 1)]

        if attempt > 0 and refit_fn is not None:
            logger.info(
                "Page %d layout overflow (%s); requesting refit (attempt %d/%d).",
                page.page_number,
                layout_check.overflow_reason,
                attempt,
                max_refit_attempts,
            )
            current_raw_html = strip_markdown_fences(
                refit_fn(
                    current_raw_html,
                    layout_check.rendered_page_count,
                    attempt,
                    layout_check.overflow_reason,
                )
            )
            scale = (
                1.0
                if attempt == 1
                else tighten_scales[min(attempt - 1, len(tighten_scales) - 1)]
            )
        elif attempt > 0:
            logger.info(
                "Page %d layout overflow (%s); tightening CSS scale to %.0f%% (attempt %d/%d).",
                page.page_number,
                layout_check.overflow_reason,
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

        layout_check = render_html_to_pdf_with_check(full_html, pdf_output_path)
        if layout_check.ok:
            break

    if not layout_check.ok:
        logger.warning(
            "Page %d still failed 1:1 fit (%s) after %d attempts.",
            page.page_number,
            layout_check.overflow_reason,
            attempts,
        )

    return PageRenderResult(
        page_number=page.page_number,
        html_path=html_output_path,
        pdf_path=pdf_output_path,
        rendered_page_count=layout_check.rendered_page_count,
        attempts=attempts,
        overflow_reason=layout_check.overflow_reason,
    )
