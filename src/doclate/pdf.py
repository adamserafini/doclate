"""Stage 1 (PDF inspection & rendering) and Stage 5 (PDF assembly)."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

import pypdf
import pypdfium2 as pdfium

from doclate.cache import CacheManager, compute_file_hash
from doclate.models import DocumentInfo, PageInfo

logger = logging.getLogger(__name__)


def inspect_pdf(pdf_path: Path, content_hash: str | None = None) -> DocumentInfo:
    """Inspect a PDF's dimensions and extract embedded OCR/text layer per page."""
    if not pdf_path.exists():
        raise FileNotFoundError(f"Input PDF not found: {pdf_path}")

    resolved_hash = content_hash or compute_file_hash(pdf_path)
    reader = pypdf.PdfReader(str(pdf_path))
    pages: list[PageInfo] = []

    for index, page in enumerate(reader.pages, start=1):
        box = page.cropbox or page.mediabox
        width_pt = float(box.width)
        height_pt = float(box.height)
        rotation = int(page.rotation or 0) % 360
        if rotation in (90, 270):
            width_pt, height_pt = height_pt, width_pt

        text = page.extract_text() or ""
        pages.append(
            PageInfo(
                page_number=index,
                width_pt=width_pt,
                height_pt=height_pt,
                text=text,
            )
        )

    doc_info = DocumentInfo(
        input_path=pdf_path,
        content_hash=resolved_hash,
        page_count=len(pages),
        pages=pages,
    )

    if not doc_info.has_extractable_text:
        logger.warning(
            "Input PDF %s appears to lack an embedded text layer (avg %.1f chars/page). "
            "For best results, preprocess scanned PDFs with ocrmypdf first "
            "(e.g. `ocrmypdf -l <lang> --deskew input.pdf input_ocr.pdf`).",
            pdf_path.name,
            doc_info.average_chars_per_page,
        )

    return doc_info


def render_page_images(
    pdf_path: Path,
    page_numbers: Sequence[int],
    cache: CacheManager,
    dpi: int = 200,
    force: bool = False,
) -> dict[int, Path]:
    """Render selected 1-indexed PDF pages to PNG images in the cache directory."""
    cache.ensure_dirs()
    scale = dpi / 72.0
    rendered: dict[int, Path] = {}

    pages_to_render: list[int] = []
    for page_num in page_numbers:
        img_path = cache.page_image_path(page_num, dpi)
        rendered[page_num] = img_path
        if force or not img_path.exists():
            pages_to_render.append(page_num)

    if not pages_to_render:
        return rendered

    pdf_doc = pdfium.PdfDocument(str(pdf_path))
    try:
        for page_num in pages_to_render:
            page = pdf_doc[page_num - 1]
            try:
                bitmap = page.render(scale=scale)
                try:
                    pil_image = bitmap.to_pil()
                    pil_image.save(rendered[page_num], format="PNG")
                finally:
                    bitmap.close()
            finally:
                page.close()
    finally:
        pdf_doc.close()

    return rendered


def merge_pdfs(page_pdfs: Sequence[Path], output_path: Path) -> Path:
    """Merge rendered individual English PDF pages in order into the final PDF."""
    if not page_pdfs:
        raise ValueError("No page PDFs provided to merge.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    writer = pypdf.PdfWriter()
    for page_pdf in page_pdfs:
        writer.append(str(page_pdf))

    with output_path.open("wb") as handle:
        writer.write(handle)

    return output_path
