"""Stage 2 & 3: Gemini API client for style/glossary analysis and page translation."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image

from doclate.models import DocumentStyleAndGlossary, GlossaryEntry, PageInfo

logger = logging.getLogger(__name__)

T = TypeVar("T")

_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}


class GeminiTranslator:
    """Wrapper around the official google-genai SDK with retry/backoff."""

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        max_retries: int = 4,
        base_backoff_s: float = 2.0,
    ) -> None:
        resolved_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not resolved_key:
            raise RuntimeError(
                "GEMINI_API_KEY environment variable is not set. "
                "Export GEMINI_API_KEY before running doclate."
            )
        self.model = model
        self.max_retries = max_retries
        self.base_backoff_s = base_backoff_s
        self.client = genai.Client(api_key=resolved_key)

    def _call_with_retry(self, fn: Callable[[], T]) -> T:
        delay = self.base_backoff_s
        for attempt in range(self.max_retries + 1):
            try:
                return fn()
            except genai_errors.APIError as exc:
                status_code = getattr(exc, "code", None)
                is_retryable = status_code in _RETRYABLE_STATUS_CODES or status_code is None
                if not is_retryable or attempt >= self.max_retries:
                    raise
                logger.warning(
                    "Transient Gemini API error (status=%s): %s. Retrying in %.1fs...",
                    status_code,
                    exc,
                    delay,
                )
                time.sleep(delay)
                delay *= 2.0
            except Exception as exc:
                if attempt >= self.max_retries:
                    raise
                logger.warning(
                    "Unexpected Gemini request error: %s. Retrying in %.1fs...",
                    exc,
                    delay,
                )
                time.sleep(delay)
                delay *= 2.0
        raise RuntimeError("Unreachable retry loop exit.")

    def analyze_document(
        self,
        sample_images: Sequence[Path],
        ocr_excerpt: str,
        source_lang: str | None,
        target_lang: str,
        custom_glossary: dict[str, str] | None = None,
    ) -> DocumentStyleAndGlossary:
        """Stage 2: Build a consistent terminology glossary and shared CSS profile."""
        custom_terms_block = ""
        if custom_glossary:
            lines = [f"- {src} -> {tgt}" for src, tgt in custom_glossary.items()]
            custom_terms_block = (
                "\nUser-provided glossary overrides (preserve these exact translations):\n"
                + "\n".join(lines)
                + "\n"
            )

        lang_hint = (
            f"The source language is `{source_lang}`."
            if source_lang
            else "Auto-detect the primary source language."
        )

        prompt = (
            "You are preparing a document-wide style and terminology guide for translating a PDF "
            f"into `{target_lang}` while preserving its exact visual layout.\n"
            f"{lang_hint}\n"
            "Inspect the attached representative page images and OCR text excerpt, then return:\n"
            "1. `detected_source_lang`: ISO 639-1 code of the source document.\n"
            "2. `glossary`: Key domain-specific terms, proper nouns, legal/technical terms, "
            "abbreviations, and recurring structural labels (such as page/sheet labels in "
            "headers/footers, e.g. 'Blatt' -> 'Page') that must be translated consistently "
            "across the whole document.\n"
            "3. `shared_css`: Clean CSS rules defining base typography (font-family, base font "
            "size, line-height, text color), heading hierarchy, table borders/padding, and "
            "running header/footer styling so all translated pages look cohesive. "
            "IMPORTANT: Do NOT set `padding`, `margin`, `width`, or `height` on `html` or `body` "
            "in `shared_css`; page outer margins are controlled per-page inside a `.page` "
            "container so body padding is never doubled.\n"
            "4. `style_notes`: Brief layout notes (including typical page margins, any left/right "
            "body text indentation relative to headers, header/footer rules, and typography).\n"
            f"{custom_terms_block}\n"
            "OCR text excerpt:\n"
            f"{ocr_excerpt[:16000]}"
        )

        images = [Image.open(path) for path in sample_images]
        try:
            contents: list[object] = [prompt, *images]
            response = self._call_with_retry(
                lambda: self.client.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=DocumentStyleAndGlossary,
                    ),
                )
            )
        finally:
            for img in images:
                img.close()

        result = DocumentStyleAndGlossary.model_validate_json(response.text or "{}")

        # Merge user-provided glossary overrides so they always take precedence.
        if custom_glossary:
            merged: dict[str, GlossaryEntry] = {e.source: e for e in result.glossary}
            for src, tgt in custom_glossary.items():
                merged[src] = GlossaryEntry(source=src, target=tgt, notes="User override")
            result.glossary = list(merged.values())

        return result

    def translate_page(
        self,
        page: PageInfo,
        page_image_path: Path,
        style_and_glossary: DocumentStyleAndGlossary,
        target_lang: str,
        previous_page_tail: str = "",
    ) -> str:
        """Stage 3: Translate a single page image + OCR text into page-sized HTML/CSS."""
        glossary_lines = "\n".join(
            f"- {entry.source} => {entry.target}"
            + (f" ({entry.notes})" if entry.notes else "")
            for entry in style_and_glossary.glossary
        )

        prev_context = (
            f"\nTrailing context from previous page (for sentence continuity only; do NOT "
            f"repeat it on this page):\n{previous_page_tail}\n"
            if previous_page_tail
            else ""
        )

        prompt = (
            f"Translate Page {page.page_number} of this document into `{target_lang}` and "
            "reconstruct its visual layout as clean, self-contained HTML.\n\n"
            "Requirements:\n"
            f"- Target page dimensions: {page.width_pt:.2f}pt wide x {page.height_pt:.2f}pt tall "
            "(`@page` already has `margin: 0` and this exact size).\n"
            "- Page box contract: Keep `html, body { margin: 0; padding: 0; }` and wrap the "
            "entire page in a single `<div class=\"page\">` with "
            f"`width: 100%; min-height: {page.height_pt:.2f}pt; height: auto; display: flex; "
            "flex-direction: column;` and the source page's visual padding. Do NOT set a fixed "
            "`height` on `.page` and do NOT use `position: absolute` for the footer — use "
            "`flex: 1 0 auto;` on the body content container and `margin-top: auto;` on the "
            "footer so body content NEVER collides with the footer and any overflow paginates "
            "cleanly for detection. NEVER put padding on both `body` and `.page`.\n"
            "- The rendered output MUST fit strictly on ONE single page matching the source layout "
            "(1:1 page alignment), with clear breathing room (at least 10pt) between the last "
            "body element and the running footer.\n"
            "- Faithfully match the source page's visual geometry: outer margins, any extra "
            "left/right indentation of body text relative to headers/letterheads, column widths, "
            "horizontal rules, tables, borders, headings, numbering, exact bold/italic/regular "
            "font weight per row/label, footnotes, and running headers/footers.\n"
            "- Image is ground truth: Treat the attached page image as the authoritative source "
            "for both text and layout. Use the extracted OCR text only as a secondary reference "
            "for small or blurry text; IGNORE any stray characters, digits, or garbage in the OCR "
            "text (e.g. OCR noise from logos, stamps, borders, or speckles) that are NOT actually "
            "visible as text on the page image.\n"
            "- Do NOT attempt to recreate decorative logos, crests, or illustrations using CSS "
            "shapes or hand-coded SVG approximations; simply omit decorative logos (leaving clean "
            "whitespace where appropriate).\n"
            "- Avoid CSS `float` for layout (prefer HTML tables, flexbox, or normal block flow) "
            "so elements never overlap in WeasyPrint.\n"
            "- Preserve exact paragraph boundaries (do not merge or split paragraphs) and "
            "translate accurately without adding or omitting words. NEVER emit bracketed "
            "placeholders like `[value]` or `[specification]` — transcribe every exact number, "
            "unit, and phrase directly from the page image.\n"
            "- Return ONLY valid HTML (either an HTML body fragment or a complete HTML document "
            "with page-specific <style> rules). Do not wrap in explanations.\n"
            "- Shared CSS (loaded BEFORE your page-specific <style> rules):\n"
            f"```css\n{style_and_glossary.shared_css}\n```\n"
            + (
                f"- Document style notes: {style_and_glossary.style_notes}\n"
                if style_and_glossary.style_notes
                else ""
            )
            + (f"- Terminology glossary:\n{glossary_lines}\n" if glossary_lines else "")
            + prev_context
            + "\nExtracted OCR text reference for this page:\n"
            f"{page.text}"
        )

        with Image.open(page_image_path) as image:
            response = self._call_with_retry(
                lambda: self.client.models.generate_content(
                    model=self.model,
                    contents=[prompt, image],
                )
            )

        if not response.text:
            raise RuntimeError(f"Gemini returned an empty response for page {page.page_number}.")
        return response.text

    def refit_page(
        self,
        page: PageInfo,
        page_image_path: Path,
        current_html: str,
        rendered_page_count: int,
        overflow_reason: str = "",
    ) -> str:
        """Stage 4 helper: Ask Gemini to tighten an overflowing HTML page to fit 1 page."""
        issue = overflow_reason or (
            f"overflowed to {rendered_page_count} rendered pages instead of 1"
        )
        prompt = (
            f"Page {page.page_number} failed 1:1 page fit ({issue}) for target page size "
            f"{page.width_pt:.2f}pt x {page.height_pt:.2f}pt.\n"
            "Adjust the CSS spacing, top/bottom padding, element margins, table cell padding, "
            "line-height, and/or font sizes in the HTML below so ALL translated content fits "
            "cleanly onto ONE single page with at least 10pt of clear whitespace above any "
            "running footer, while preserving the visual layout and ALL text content.\n"
            "Also ensure `.page` uses `min-height: "
            f"{page.height_pt:.2f}pt; height: auto; display: flex; flex-direction: column;` "
            "with `flex: 1 0 auto;` on the body container and `margin-top: auto;` on the footer "
            "(never fixed `height` on `.page` or `position: absolute` on the footer).\n"
            "Return ONLY the updated HTML.\n\n"
            f"Current HTML:\n{current_html}"
        )

        with Image.open(page_image_path) as image:
            response = self._call_with_retry(
                lambda: self.client.models.generate_content(
                    model=self.model,
                    contents=[prompt, image],
                )
            )

        if not response.text:
            return current_html
        return response.text
