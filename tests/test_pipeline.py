"""End-to-end tests for PDF inspection, rendering, overflow refit, and pipeline orchestration."""

from __future__ import annotations

from pathlib import Path

import pypdf
import weasyprint

from doclate.config import RunConfig
from doclate.models import DocumentStyleAndGlossary, GlossaryEntry, PageInfo
from doclate.pipeline import run_pipeline
from doclate.renderer import build_page_document, render_and_verify_page


def _create_sample_pdf(path: Path) -> None:
    """Create a 2-page A4 searchable PDF using WeasyPrint."""
    html = """
    <!DOCTYPE html>
    <html>
      <head>
        <style>
          @page { size: 595pt 842pt; margin: 40pt; }
          .page { page-break-after: always; }
          .page:last-child { page-break-after: auto; }
        </style>
      </head>
      <body>
        <div class="page">
          <h1>Kapitel 1: Einführung</h1>
          <p>Dies ist ein Beispieltext auf der ersten Seite des Dokuments.</p>
        </div>
        <div class="page">
          <h1>Kapitel 2: Zusammenfassung</h1>
          <p>Dies ist ein Beispieltext auf der zweiten Seite des Dokuments.</p>
        </div>
      </body>
    </html>
    """
    weasyprint.HTML(string=html).write_pdf(target=str(path))


class FakeTranslator:
    """Deterministic in-memory translator for exercising the 5-stage pipeline."""

    def __init__(self) -> None:
        self.analyze_calls = 0
        self.translate_calls: list[int] = []
        self.refit_calls: list[int] = []

    def analyze_document(
        self,
        sample_images: list[Path],
        ocr_excerpt: str,
        source_lang: str | None,
        target_lang: str,
        custom_glossary: dict[str, str] | None = None,
    ) -> DocumentStyleAndGlossary:
        self.analyze_calls += 1
        assert len(sample_images) >= 1
        assert all(p.exists() for p in sample_images)
        return DocumentStyleAndGlossary(
            detected_source_lang=source_lang or "de",
            glossary=[GlossaryEntry(source="Kapitel", target="Chapter")],
            shared_css="body { font-family: sans-serif; padding: 40pt; font-size: 11pt; }",
            style_notes="Standard A4 layout",
        )

    def translate_page(
        self,
        page: PageInfo,
        page_image_path: Path,
        style_and_glossary: DocumentStyleAndGlossary,
        target_lang: str,
        previous_page_tail: str = "",
    ) -> str:
        self.translate_calls.append(page.page_number)
        assert page_image_path.exists()
        return (
            f"<div><h1>Chapter {page.page_number}</h1>"
            f"<p>Translated content for page {page.page_number}.</p></div>"
        )

    def refit_page(
        self,
        page: PageInfo,
        page_image_path: Path,
        current_html: str,
        rendered_page_count: int,
        overflow_reason: str = "",
    ) -> str:
        self.refit_calls.append(page.page_number)
        return f"<div><p>Compact content for page {page.page_number}.</p></div>"


def test_pipeline_end_to_end_and_cache_reuse(tmp_path: Path) -> None:
    input_pdf = tmp_path / "source_ocr.pdf"
    output_pdf = tmp_path / "output_en.pdf"
    cache_root = tmp_path / "cache"
    _create_sample_pdf(input_pdf)

    translator = FakeTranslator()
    config = RunConfig(input_pdf=input_pdf, output_pdf=output_pdf, dpi=72)

    result = run_pipeline(config, translator=translator, cache_root=cache_root)

    assert result.output_pdf == output_pdf
    assert output_pdf.exists()
    assert result.processed_pages == [1, 2]
    assert result.overflow_pages == []
    assert translator.analyze_calls == 1
    assert sorted(translator.translate_calls) == [1, 2]

    reader = pypdf.PdfReader(str(output_pdf))
    assert len(reader.pages) == 2
    assert round(float(reader.pages[0].mediabox.width)) == 595
    assert round(float(reader.pages[0].mediabox.height)) == 842
    assert "Chapter 1" in (reader.pages[0].extract_text() or "")
    assert "Chapter 2" in (reader.pages[1].extract_text() or "")

    # Second run should reuse cached style/glossary and per-page artifacts
    result_cached = run_pipeline(config, translator=translator, cache_root=cache_root)
    assert result_cached.processed_pages == [1, 2]
    assert translator.analyze_calls == 1
    assert len(translator.translate_calls) == 2

    # Targeted --pages 2 --no-cache should only re-run page 2 and output 1 page
    regen_config = RunConfig(
        input_pdf=input_pdf,
        output_pdf=tmp_path / "page2_only.pdf",
        pages="2",
        dpi=72,
        no_cache=True,
    )
    result_regen = run_pipeline(regen_config, translator=translator, cache_root=cache_root)
    assert result_regen.processed_pages == [2]
    assert translator.analyze_calls == 1
    assert translator.translate_calls.count(2) == 2

    # --refresh-pages 1 should regenerate only page 1 while outputting the full 2-page PDF
    refresh_output = tmp_path / "full_refreshed.pdf"
    refresh_config = RunConfig(
        input_pdf=input_pdf,
        output_pdf=refresh_output,
        refresh_pages="1",
        dpi=72,
    )
    result_refresh = run_pipeline(refresh_config, translator=translator, cache_root=cache_root)
    assert result_refresh.processed_pages == [1, 2]
    assert len(pypdf.PdfReader(str(refresh_output)).pages) == 2
    assert translator.analyze_calls == 1
    assert translator.translate_calls.count(1) == 2
    assert translator.translate_calls.count(2) == 2

    # Switching model must not reuse the previous model's cached pages or glossary
    other_model_config = RunConfig(
        input_pdf=input_pdf,
        output_pdf=tmp_path / "other_model.pdf",
        model="gemini-alt-model",
        dpi=72,
    )
    result_other = run_pipeline(other_model_config, translator=translator, cache_root=cache_root)
    assert result_other.cache_dir != result.cache_dir
    assert translator.analyze_calls == 2
    assert len(translator.translate_calls) == 6


def test_render_and_verify_page_triggers_refit_on_overflow(tmp_path: Path) -> None:
    page = PageInfo(page_number=1, width_pt=400.0, height_pt=300.0, text="Sample")
    overflowing_html = "<div>" + ("<p>Tall paragraph line.</p>" * 40) + "</div>"
    refit_called = False

    def fake_refit(_html: str, count: int, _attempt: int, _reason: str) -> str:
        nonlocal refit_called
        refit_called = True
        assert count > 1
        return "<div><p>Refitted content on one page.</p></div>"

    result = render_and_verify_page(
        page=page,
        raw_html=overflowing_html,
        shared_css="body { padding: 12pt; font-size: 12pt; }",
        html_output_path=tmp_path / "page_1.html",
        pdf_output_path=tmp_path / "page_1.pdf",
        max_refit_attempts=2,
        refit_fn=fake_refit,
    )

    assert refit_called is True
    assert result.fits_single_page is True
    assert result.attempts == 2


def test_render_and_verify_page_detects_footer_collision_on_single_page(tmp_path: Path) -> None:
    page = PageInfo(page_number=1, width_pt=400.0, height_pt=300.0, text="Sample")
    colliding_html = """
    <!DOCTYPE html>
    <html>
      <head>
        <style>
          .page {
            width: 100%;
            height: 300pt;
            position: relative;
            padding: 20pt 20pt 45pt 20pt;
          }
          p { margin: 0 0 6pt 0; font-size: 11pt; line-height: 1.4; }
          .running-footer {
            position: absolute;
            left: 20pt;
            right: 20pt;
            bottom: 45pt;
            border-top: 1pt solid #000;
            padding-top: 4pt;
            text-align: center;
          }
        </style>
      </head>
      <body>
        <div class="page">
          <div class="body-content">
            """ + ("<p>Line of overflowing body text.</p>" * 12) + """
          </div>
          <div class="running-footer">Page 1 of 10</div>
        </div>
      </body>
    </html>
    """
    seen_reasons: list[str] = []

    def fake_refit(_html: str, count: int, _attempt: int, reason: str) -> str:
        assert count == 1
        seen_reasons.append(reason)
        return (
            '<div class="page" style="min-height: 300pt; padding: 20pt; '
            'display: flex; flex-direction: column;">'
            '<div class="body-content" style="flex: 1 0 auto;">'
            "<p>Tightened body content that stays well above the footer.</p>"
            "</div>"
            '<div class="running-footer" style="border-top: 1pt solid #000; '
            'padding-top: 4pt; margin-top: auto; text-align: center;">'
            "Page 1 of 10</div></div>"
        )

    result = render_and_verify_page(
        page=page,
        raw_html=colliding_html,
        shared_css="",
        html_output_path=tmp_path / "footer_collision.html",
        pdf_output_path=tmp_path / "footer_collision.pdf",
        max_refit_attempts=2,
        refit_fn=fake_refit,
    )

    assert len(seen_reasons) == 1
    assert "footer" in seen_reasons[0]
    assert result.fits_single_page is True
    assert result.attempts == 2


def test_build_page_document_shared_css_precedes_page_style() -> None:
    page_html = (
        "<!DOCTYPE html><html><head><style>body { padding: 0; }</style></head>"
        "<body><div class='page'>Hello</div></body></html>"
    )
    built = build_page_document(
        html_content=page_html,
        shared_css="body { padding: 20mm; font-size: 10pt; }",
        width_pt=595.2,
        height_pt=841.92,
    )
    shared_idx = built.index('id="doclate-shared-rules"')
    page_style_idx = built.index("<style>body { padding: 0; }</style>")
    lock_idx = built.index('id="doclate-page-lock"')

    assert shared_idx < page_style_idx < lock_idx

