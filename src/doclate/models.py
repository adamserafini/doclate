"""Core data models for the doclate translation pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field


@dataclass(frozen=True)
class PageInfo:
    """Metadata and extracted OCR text for a single source PDF page."""

    page_number: int  # 1-indexed
    width_pt: float
    height_pt: float
    text: str

    @property
    def char_count(self) -> int:
        return len(self.text.strip())


@dataclass(frozen=True)
class DocumentInfo:
    """Inspected metadata for the input PDF."""

    input_path: Path
    content_hash: str
    page_count: int
    pages: list[PageInfo]

    @property
    def average_chars_per_page(self) -> float:
        if not self.pages:
            return 0.0
        return sum(p.char_count for p in self.pages) / len(self.pages)

    @property
    def has_extractable_text(self) -> bool:
        """Heuristic check for whether the PDF has an embedded text/OCR layer."""
        return self.average_chars_per_page >= 20.0


class GlossaryEntry(BaseModel):
    """A single terminology mapping entry."""

    source: str = Field(description="Term or phrase in the source language.")
    target: str = Field(description="Consistent translation in the target language.")
    notes: str = Field(default="", description="Optional disambiguation or domain note.")


class DocumentStyleAndGlossary(BaseModel):
    """Structured output from Stage 2 (document-wide style & glossary pass)."""

    detected_source_lang: str = Field(
        description="ISO 639-1 language code detected from the document (e.g. 'de', 'fr')."
    )
    glossary: list[GlossaryEntry] = Field(
        default_factory=list,
        description="Domain terms, proper nouns, and abbreviations to translate consistently.",
    )
    shared_css: str = Field(
        default="",
        description="Shared CSS typography and layout rules applied across all pages.",
    )
    style_notes: str = Field(
        default="",
        description="Brief notes describing the document's layout conventions.",
    )


@dataclass(frozen=True)
class PageRenderResult:
    """Result of rendering and verifying 1:1 page fit for a single page."""

    page_number: int
    html_path: Path
    pdf_path: Path
    rendered_page_count: int
    attempts: int
    overflow_reason: str = ""

    @property
    def fits_single_page(self) -> bool:
        return self.rendered_page_count == 1 and not self.overflow_reason


@dataclass
class PipelineResult:
    """Summary of a completed doclate pipeline run."""

    output_pdf: Path
    cache_dir: Path
    processed_pages: list[int]
    overflow_pages: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
