"""Tests for doclate.cache."""

from __future__ import annotations

from pathlib import Path

import pytest

from doclate.cache import CacheManager, compute_file_hash, get_cache_root, sanitize_stem
from doclate.models import DocumentStyleAndGlossary, GlossaryEntry


def test_get_cache_root_respects_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert get_cache_root() == tmp_path / "doclate"


def test_sanitize_stem() -> None:
    assert sanitize_stem("My Report (2025)!") == "My_Report_2025"
    assert sanitize_stem("...") == "document"


def test_cache_manager_deterministic_and_roundtrip(tmp_path: Path) -> None:
    pdf_file = tmp_path / "sample doc.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 fake content")

    expected_hash = compute_file_hash(pdf_file)
    cache = CacheManager(pdf_file, root=tmp_path / "cache")

    assert cache.cache_dir == tmp_path / "cache" / f"sample_doc-{expected_hash}"

    style = DocumentStyleAndGlossary(
        detected_source_lang="de",
        glossary=[GlossaryEntry(source="Anlage", target="Annex")],
        shared_css="body { font-family: sans-serif; }",
        style_notes="Clean two-column layout",
    )
    cache.save_style_glossary(style)

    loaded = cache.load_style_glossary()
    assert loaded == style
    assert cache.shared_css_path.read_text(encoding="utf-8") == style.shared_css

    cache.save_page_html(1, "<p>Hello</p>")
    assert cache.load_page_html(1) == "<p>Hello</p>"
    assert cache.load_page_html(2) is None
