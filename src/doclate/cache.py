"""Deterministic per-document artifact caching under $XDG_CACHE_HOME/doclate."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from doclate.config import DEFAULT_MODEL
from doclate.models import DocumentStyleAndGlossary

_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")


def compute_file_hash(path: Path, length: int = 12) -> str:
    """Compute a deterministic SHA-256 hex digest prefix for a file."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()[:length]


def get_cache_root() -> Path:
    """Return the root cache directory respecting $XDG_CACHE_HOME."""
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache).expanduser() if xdg_cache else Path.home() / ".cache"
    return base / "doclate"


def sanitize_stem(stem: str) -> str:
    """Sanitize a PDF filename stem for use in cache directory names."""
    cleaned = _SAFE_STEM_RE.sub("_", stem).strip("._-")
    return cleaned or "document"


class CacheManager:
    """Manages deterministic, model-aware cached artifacts for a single input PDF."""

    def __init__(
        self,
        input_pdf: Path,
        content_hash: str | None = None,
        model: str = DEFAULT_MODEL,
        root: Path | None = None,
    ):
        self.input_pdf = input_pdf
        self.content_hash = content_hash or compute_file_hash(input_pdf)
        self.model = model
        cache_root = root if root is not None else get_cache_root()
        stem = sanitize_stem(input_pdf.stem)
        model_slug = sanitize_stem(model)
        self.doc_cache_dir = cache_root / f"{stem}-{self.content_hash}"
        self.images_dir = self.doc_cache_dir / "images"
        self.cache_dir = self.doc_cache_dir / "models" / model_slug
        self.pages_dir = self.cache_dir / "pages"

    def ensure_dirs(self) -> Path:
        """Create cache directories if they do not exist."""
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.pages_dir.mkdir(parents=True, exist_ok=True)
        return self.cache_dir

    @property
    def style_glossary_path(self) -> Path:
        return self.cache_dir / "style_glossary.json"

    @property
    def shared_css_path(self) -> Path:
        return self.cache_dir / "shared.css"

    def page_image_path(self, page_number: int, dpi: int) -> Path:
        return self.images_dir / f"page_{page_number:04d}_{dpi}dpi.png"

    def page_html_path(self, page_number: int) -> Path:
        return self.pages_dir / f"page_{page_number:04d}.html"

    def page_pdf_path(self, page_number: int) -> Path:
        return self.pages_dir / f"page_{page_number:04d}.pdf"

    def load_style_glossary(self) -> DocumentStyleAndGlossary | None:
        if not self.style_glossary_path.exists():
            return None
        return DocumentStyleAndGlossary.model_validate_json(
            self.style_glossary_path.read_text(encoding="utf-8")
        )

    def save_style_glossary(self, data: DocumentStyleAndGlossary) -> None:
        self.ensure_dirs()
        self.style_glossary_path.write_text(data.model_dump_json(indent=2), encoding="utf-8")
        self.shared_css_path.write_text(data.shared_css, encoding="utf-8")

    def load_page_html(self, page_number: int) -> str | None:
        path = self.page_html_path(page_number)
        if not path.exists():
            return None
        return path.read_text(encoding="utf-8")

    def save_page_html(self, page_number: int, html: str) -> Path:
        self.ensure_dirs()
        path = self.page_html_path(page_number)
        path.write_text(html, encoding="utf-8")
        return path
