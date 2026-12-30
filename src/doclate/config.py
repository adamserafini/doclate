"""Configuration, defaults, page-range parsing, and custom glossary loading."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MODEL = os.environ.get("DOCLATE_MODEL", "gemini-4-neon")
DEFAULT_TARGET_LANG = "en"
DEFAULT_DPI = 200
DEFAULT_CONCURRENCY = 5
MAX_REFIT_ATTEMPTS = 3


@dataclass(frozen=True)
class RunConfig:
    """Runtime configuration for a doclate translation job."""

    input_pdf: Path
    output_pdf: Path
    pages: str | None = None
    refresh_pages: str | None = None
    source_lang: str | None = None
    target_lang: str = DEFAULT_TARGET_LANG
    model: str = DEFAULT_MODEL
    dpi: int = DEFAULT_DPI
    concurrency: int = DEFAULT_CONCURRENCY
    glossary_path: Path | None = None
    no_cache: bool = False
    verbose: bool = False
    max_refit_attempts: int = MAX_REFIT_ATTEMPTS


def parse_page_spec(spec: str | None, total_pages: int) -> list[int]:
    """Parse a 1-indexed page specification like '1-5' or '1,3,10-12'.

    Returns a sorted, deduplicated list of 1-indexed page numbers.
    If ``spec`` is None or empty, returns all pages ``1..total_pages``.
    """
    if total_pages < 1:
        raise ValueError("Document has no pages.")

    if spec is None or not spec.strip():
        return list(range(1, total_pages + 1))

    selected: set[int] = set()
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"Empty token in page specification: {spec!r}")

        if "-" in part:
            bounds = part.split("-")
            if len(bounds) != 2 or not bounds[0].strip() or not bounds[1].strip():
                raise ValueError(f"Invalid page range: {part!r}")
            try:
                start = int(bounds[0].strip())
                end = int(bounds[1].strip())
            except ValueError as exc:
                raise ValueError(f"Invalid page number in range: {part!r}") from exc
            if start > end:
                raise ValueError(f"Page range start exceeds end: {part!r}")
            if start < 1 or end > total_pages:
                raise ValueError(
                    f"Page range {part!r} is out of bounds for {total_pages}-page document."
                )
            selected.update(range(start, end + 1))
        else:
            try:
                page = int(part)
            except ValueError as exc:
                raise ValueError(f"Invalid page number: {part!r}") from exc
            if page < 1 or page > total_pages:
                raise ValueError(
                    f"Page {page} is out of bounds for {total_pages}-page document."
                )
            selected.add(page)

    return sorted(selected)


def load_custom_glossary(path: Path) -> dict[str, str]:
    """Load a user-provided glossary file.

    Supported formats:
    - JSON object mapping source terms to target translations (`.json`)
    - Line-oriented text with `source = target` or tab-separated `source\\ttarget`
      (blank lines and `#` comments ignored)
    """
    raw = path.read_text(encoding="utf-8")

    if path.suffix.lower() == ".json":
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(
                "JSON glossary must be an object mapping source terms to translations."
            )
        return {str(k).strip(): str(v).strip() for k, v in data.items() if str(k).strip()}

    entries: dict[str, str] = {}
    for line_no, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "\t" in stripped:
            source, target = stripped.split("\t", 1)
        elif "=" in stripped:
            source, target = stripped.split("=", 1)
        else:
            raise ValueError(
                f"Invalid glossary entry on line {line_no} of {path}: expected 'source = target' "
                "or tab-separated columns."
            )
        source = source.strip()
        target = target.strip()
        if source and target:
            entries[source] = target

    return entries
