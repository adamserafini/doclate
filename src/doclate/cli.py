"""Command-line interface for doclate."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from doclate import __version__
from doclate.config import (
    DEFAULT_CONCURRENCY,
    DEFAULT_DPI,
    DEFAULT_MODEL,
    DEFAULT_TARGET_LANG,
    RunConfig,
)
from doclate.pipeline import run_pipeline


def build_parser() -> argparse.ArgumentParser:
    """Build the doclate CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="doclate",
        description=(
            "Translate PDF documents into English while preserving layout and 1:1 page alignment."
        ),
    )
    parser.add_argument(
        "input_pdf",
        type=Path,
        help="Path to the source PDF (preferably searchable/deskewed via ocrmypdf).",
    )
    parser.add_argument(
        "output_pdf",
        type=Path,
        help="Path where the translated English PDF will be written.",
    )
    parser.add_argument(
        "--pages",
        type=str,
        default=None,
        help="Subset of 1-indexed pages to translate (e.g. '1-5' or '1,3,10-12').",
    )
    parser.add_argument(
        "--refresh-pages",
        type=str,
        default=None,
        help=(
            "Subset of 1-indexed pages to regenerate ignoring cache while reusing cached "
            "artifacts for all other pages (e.g. '1,15' or '40-42')."
        ),
    )
    parser.add_argument(
        "--source-lang",
        type=str,
        default=None,
        help="Source language code (e.g. 'de'); auto-detected by default.",
    )
    parser.add_argument(
        "--target-lang",
        type=str,
        default=DEFAULT_TARGET_LANG,
        help=f"Target language code (default: {DEFAULT_TARGET_LANG}).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=DEFAULT_MODEL,
        help=f"Gemini model ID to use (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=DEFAULT_DPI,
        help=f"Render resolution for source page images sent to Gemini (default: {DEFAULT_DPI}).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help=f"Number of pages to translate concurrently (default: {DEFAULT_CONCURRENCY}).",
    )
    parser.add_argument(
        "--glossary",
        type=Path,
        default=None,
        help="Optional custom term mapping file (.json, or 'source = target' / TSV text).",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Ignore cached artifacts and re-run selected pages from scratch.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def parse_args(argv: list[str] | None = None) -> RunConfig:
    """Parse CLI arguments into a RunConfig instance."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.dpi <= 0:
        parser.error("--dpi must be a positive integer.")
    if args.concurrency <= 0:
        parser.error("--concurrency must be a positive integer.")

    return RunConfig(
        input_pdf=args.input_pdf,
        output_pdf=args.output_pdf,
        pages=args.pages,
        refresh_pages=args.refresh_pages,
        source_lang=args.source_lang,
        target_lang=args.target_lang,
        model=args.model,
        dpi=args.dpi,
        concurrency=args.concurrency,
        glossary_path=args.glossary,
        no_cache=args.no_cache,
        verbose=args.verbose,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    config = parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if config.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )
    if not config.verbose:
        for noisy_logger in (
            "weasyprint",
            "weasyprint.progress",
            "fontTools",
            "httpx",
            "google_genai.models",
        ):
            logging.getLogger(noisy_logger).setLevel(logging.WARNING)

    try:
        result = run_pipeline(config)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Cache:  {result.cache_dir}")
    print(f"Output: {result.output_pdf} ({len(result.processed_pages)} page(s))")
    if result.overflow_pages:
        print(
            f"Warning: Page(s) {result.overflow_pages} still overflowed 1:1 alignment.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
