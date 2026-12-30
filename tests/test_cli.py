"""Tests for doclate.cli."""

from __future__ import annotations

from pathlib import Path

from doclate.cli import parse_args
from doclate.config import DEFAULT_CONCURRENCY, DEFAULT_DPI, DEFAULT_MODEL, DEFAULT_TARGET_LANG


def test_parse_args_defaults() -> None:
    cfg = parse_args(["input_ocr.pdf", "output_en.pdf"])
    assert cfg.input_pdf == Path("input_ocr.pdf")
    assert cfg.output_pdf == Path("output_en.pdf")
    assert cfg.pages is None
    assert cfg.refresh_pages is None
    assert cfg.source_lang is None
    assert cfg.target_lang == DEFAULT_TARGET_LANG
    assert cfg.model == DEFAULT_MODEL
    assert cfg.dpi == DEFAULT_DPI
    assert cfg.concurrency == DEFAULT_CONCURRENCY
    assert cfg.glossary_path is None
    assert cfg.no_cache is False


def test_parse_args_all_options() -> None:
    cfg = parse_args(
        [
            "in.pdf",
            "out.pdf",
            "--pages",
            "1,3-5",
            "--refresh-pages",
            "3",
            "--source-lang",
            "de",
            "--target-lang",
            "en",
            "--model",
            "gemini-2.5-pro",
            "--dpi",
            "300",
            "--concurrency",
            "8",
            "--glossary",
            "terms.json",
            "--no-cache",
            "--verbose",
        ]
    )
    assert cfg.pages == "1,3-5"
    assert cfg.refresh_pages == "3"
    assert cfg.source_lang == "de"
    assert cfg.target_lang == "en"
    assert cfg.model == "gemini-2.5-pro"
    assert cfg.dpi == 300
    assert cfg.concurrency == 8
    assert cfg.glossary_path == Path("terms.json")
    assert cfg.no_cache is True
    assert cfg.verbose is True
