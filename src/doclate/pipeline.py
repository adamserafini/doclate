"""End-to-end orchestration of the 5-stage doclate translation pipeline."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Protocol

from doclate.cache import CacheManager, compute_file_hash
from doclate.config import RunConfig, load_custom_glossary, parse_page_spec
from doclate.gemini import GeminiTranslator
from doclate.models import DocumentInfo, DocumentStyleAndGlossary, PageInfo, PipelineResult
from doclate.pdf import inspect_pdf, merge_pdfs, render_page_images
from doclate.renderer import render_and_verify_page

logger = logging.getLogger(__name__)


class TranslatorProtocol(Protocol):
    """Protocol satisfied by GeminiTranslator (and test fakes)."""

    def analyze_document(
        self,
        sample_images: list[Path],
        ocr_excerpt: str,
        source_lang: str | None,
        target_lang: str,
        custom_glossary: dict[str, str] | None = None,
    ) -> DocumentStyleAndGlossary: ...

    def translate_page(
        self,
        page: PageInfo,
        page_image_path: Path,
        style_and_glossary: DocumentStyleAndGlossary,
        target_lang: str,
        previous_page_tail: str = "",
    ) -> str: ...

    def refit_page(
        self,
        page: PageInfo,
        page_image_path: Path,
        current_html: str,
        rendered_page_count: int,
        overflow_reason: str = "",
    ) -> str: ...


def _select_sample_pages(page_numbers: list[int], max_samples: int = 3) -> list[int]:
    """Choose representative page numbers (first, middle, last) for Stage 2 analysis."""
    if len(page_numbers) <= max_samples:
        return list(page_numbers)
    first = page_numbers[0]
    middle = page_numbers[len(page_numbers) // 2]
    last = page_numbers[-1]
    return sorted({first, middle, last})


def _build_ocr_excerpt(doc: DocumentInfo, page_numbers: list[int]) -> str:
    """Combine OCR text across selected pages for terminology extraction."""
    page_map = {p.page_number: p for p in doc.pages}
    chunks = [
        f"--- Page {num} ---\n{page_map[num].text.strip()}"
        for num in page_numbers
        if num in page_map and page_map[num].text.strip()
    ]
    return "\n\n".join(chunks)


def run_pipeline(
    config: RunConfig,
    translator: TranslatorProtocol | None = None,
    cache_root: Path | None = None,
) -> PipelineResult:
    """Execute the 5-stage doclate PDF translation pipeline."""
    warnings: list[str] = []

    # Initialize deterministic, model-aware cache directory
    content_hash = compute_file_hash(config.input_pdf)
    cache = CacheManager(
        config.input_pdf,
        content_hash=content_hash,
        model=config.model,
        root=cache_root,
    )
    cache.ensure_dirs()
    logger.info("Cache directory: %s", cache.cache_dir)

    # Stage 1: Ingest, inspect & render pages
    logger.info("Stage 1/5: Inspecting %s...", config.input_pdf)
    doc_info = inspect_pdf(config.input_pdf, content_hash=content_hash)
    if not doc_info.has_extractable_text:
        warnings.append(
            "Input PDF appears to have little or no extractable text; consider preprocessing "
            "with ocrmypdf first."
        )

    selected_pages = parse_page_spec(config.pages, doc_info.page_count)
    refresh_set = (
        set(parse_page_spec(config.refresh_pages, doc_info.page_count))
        if config.refresh_pages
        else set()
    )
    logger.info(
        "Selected %d of %d page(s): %s",
        len(selected_pages),
        doc_info.page_count,
        selected_pages,
    )
    if refresh_set:
        logger.info("Refreshing cached page(s): %s", sorted(refresh_set))

    page_images = render_page_images(
        pdf_path=config.input_pdf,
        page_numbers=selected_pages,
        cache=cache,
        dpi=config.dpi,
        force=config.no_cache,
    )

    custom_glossary = (
        load_custom_glossary(config.glossary_path) if config.glossary_path else None
    )

    # Lazy, thread-safe translator creation (only instantiate if we actually need an API call)
    active_translator: TranslatorProtocol | None = translator
    translator_lock = threading.Lock()

    def get_translator() -> TranslatorProtocol:
        nonlocal active_translator
        with translator_lock:
            if active_translator is None:
                active_translator = GeminiTranslator(model=config.model)
            return active_translator

    # Stage 2: Document-wide style & glossary pass
    refresh_style = config.no_cache and config.pages is None and config.refresh_pages is None
    style_and_glossary = None if refresh_style else cache.load_style_glossary()
    if style_and_glossary is None:
        logger.info("Stage 2/5: Building document-wide glossary & shared CSS profile...")
        sample_page_nums = _select_sample_pages(selected_pages)
        sample_images = [page_images[num] for num in sample_page_nums]
        ocr_excerpt = _build_ocr_excerpt(doc_info, selected_pages)
        style_and_glossary = get_translator().analyze_document(
            sample_images=sample_images,
            ocr_excerpt=ocr_excerpt,
            source_lang=config.source_lang,
            target_lang=config.target_lang,
            custom_glossary=custom_glossary,
        )
        cache.save_style_glossary(style_and_glossary)
    else:
        logger.info("Stage 2/5: Reusing cached glossary & shared CSS profile.")

    # Stage 3 & 4: Translate each page + render & verify 1:1 page alignment
    page_map = {p.page_number: p for p in doc_info.pages}
    page_pdf_map: dict[int, Path] = {}
    overflow_map: dict[int, tuple[int, int, str]] = {}
    pages_to_process: list[int] = []

    for page_num in selected_pages:
        html_path = cache.page_html_path(page_num)
        pdf_path = cache.page_pdf_path(page_num)
        force_page = config.no_cache or (page_num in refresh_set)
        if not force_page and html_path.exists() and pdf_path.exists():
            logger.info("Page %d/%d: Reusing cached HTML & PDF.", page_num, doc_info.page_count)
            page_pdf_map[page_num] = pdf_path
        else:
            pages_to_process.append(page_num)

    def _process_page(page_num: int) -> tuple[int, Path, bool, int, int, str]:
        page_info = page_map[page_num]
        html_path = cache.page_html_path(page_num)
        pdf_path = cache.page_pdf_path(page_num)

        logger.info("Stage 3/5: Translating page %d/%d...", page_num, doc_info.page_count)
        prev_tail = ""
        if page_num > 1 and (page_num - 1) in page_map:
            prev_text = page_map[page_num - 1].text.strip()
            prev_tail = prev_text[-300:] if prev_text else ""

        raw_html = get_translator().translate_page(
            page=page_info,
            page_image_path=page_images[page_num],
            style_and_glossary=style_and_glossary,
            target_lang=config.target_lang,
            previous_page_tail=prev_tail,
        )

        logger.info("Stage 4/5: Rendering & verifying 1:1 fit for page %d...", page_num)

        def _refit(
            current_html: str,
            count: int,
            _attempt: int,
            reason: str,
            _p: PageInfo = page_info,
        ) -> str:
            return get_translator().refit_page(
                page=_p,
                page_image_path=page_images[_p.page_number],
                current_html=current_html,
                rendered_page_count=count,
                overflow_reason=reason,
            )

        render_result = render_and_verify_page(
            page=page_info,
            raw_html=raw_html,
            shared_css=style_and_glossary.shared_css,
            html_output_path=html_path,
            pdf_output_path=pdf_path,
            max_refit_attempts=config.max_refit_attempts,
            refit_fn=_refit,
        )
        return (
            page_num,
            render_result.pdf_path,
            render_result.fits_single_page,
            render_result.rendered_page_count,
            render_result.attempts,
            render_result.overflow_reason,
        )

    workers = max(1, min(config.concurrency, len(pages_to_process))) if pages_to_process else 1
    if workers > 1:
        logger.info(
            "Processing %d page(s) with concurrency=%d (model=%s)...",
            len(pages_to_process),
            workers,
            config.model,
        )
        # Initialize translator once before dispatching worker threads
        get_translator()
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(_process_page, num) for num in pages_to_process]
            for future in as_completed(futures):
                page_num, pdf_path, fits, rendered_count, attempts, reason = future.result()
                page_pdf_map[page_num] = pdf_path
                if not fits:
                    overflow_map[page_num] = (rendered_count, attempts, reason)
    else:
        for page_num in pages_to_process:
            _, pdf_path, fits, rendered_count, attempts, reason = _process_page(page_num)
            page_pdf_map[page_num] = pdf_path
            if not fits:
                overflow_map[page_num] = (rendered_count, attempts, reason)

    # Preserve strict 1:1 page ordering
    rendered_pdfs = [page_pdf_map[num] for num in selected_pages]
    overflow_pages = [num for num in selected_pages if num in overflow_map]
    for num in overflow_pages:
        rendered_count, attempts, reason = overflow_map[num]
        warnings.append(
            f"Page {num} failed 1:1 fit ({reason or f'{rendered_count} pages'}) "
            f"after {attempts} attempts."
        )

    # Stage 5: Assemble final English PDF
    logger.info(
        "Stage 5/5: Assembling %d page(s) into %s...",
        len(rendered_pdfs),
        config.output_pdf,
    )
    output_pdf = merge_pdfs(rendered_pdfs, config.output_pdf)

    return PipelineResult(
        output_pdf=output_pdf,
        cache_dir=cache.cache_dir,
        processed_pages=selected_pages,
        overflow_pages=overflow_pages,
        warnings=warnings,
    )
