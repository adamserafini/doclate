# doclate

A reusable Python CLI application that uses the Google Gemini API to translate PDF documents into English while preserving the original layout, tables, formatting, and **1:1 page alignment** so the translated PDF can be compared directly side-by-side with the source document.

---

## Usage

Requires Python 3.11+, [`uv`](https://docs.astral.sh/uv/), WeasyPrint system libraries (`pango`, `cairo`), and a Gemini API key:

```bash
export GEMINI_API_KEY="your-api-key"

uv run doclate input_ocr.pdf output_en.pdf
```

### Options

- `--pages`: Subset of 1-indexed pages to translate (e.g. `1-5` or `1,3,10-12`) for quick layout/prompt testing
- `--refresh-pages`: Subset of 1-indexed pages to regenerate ignoring cache while reusing cached pages for the rest of the PDF (e.g. `--refresh-pages 1,15`)
- `--source-lang`: Source language code (e.g. `de`); auto-detected by default
- `--target-lang`: Target language code (default: `en`)
- `--model`: Gemini model ID (default: `gemini-4-neon`, or `DOCLATE_MODEL` env var)
- `--dpi`: Render resolution for source page images sent to Gemini (default: `200`)
- `--concurrency`: Number of pages to translate concurrently (default: `5`)
- `--glossary`: Optional custom term mapping file (`.json`, or `source = target` / TSV text)
- `--no-cache`: Ignore cached artifacts and re-run selected pages from scratch; pairs with `--pages` (e.g. `--pages 12 --no-cache`)
- `-v`, `--verbose`: Enable debug logging
- `--version`: Show version and exit

Intermediate artifacts are stored in a deterministic, model-aware cache under `~/.cache/doclate/<pdf-stem>-<content-hash>/` (respecting `$XDG_CACHE_HOME`): rendered source page PNGs are shared in `images/`, while each model's glossary, shared stylesheet, per-page HTML, and rendered PDFs live under `models/<model>/`. The active cache path is printed on each run for easy inspection.

---

## Input Requirements

`doclate` works best on a **clean, searchable PDF** — deskewed, properly oriented, and containing an embedded text layer.

Even though `doclate` sends **page images** to Gemini so it can see the exact visual layout, preprocessing scanned documents with `ocrmypdf` provides two major benefits:
1. **Cleaner page visuals:** `--deskew` (and `--rotate-pages` when needed) straightens scanned pages before rendering them for Gemini.
2. **Reliable text layer:** Enables fast document-wide glossary extraction and gives Gemini an OCR text reference alongside the page image to improve accuracy on fine print or noisy scans.

### Preparing Scanned PDFs with `ocrmypdf`

#### 1. Install `ocrmypdf`

Make sure `tesseract`, `ghostscript`, and `qpdf` are installed, then install `ocrmypdf` via `uv`:

```bash
uv tool install ocrmypdf
```

*(On Intel macOS where newer source builds may fail due to missing wheels, use `uv tool install --no-build ocrmypdf`.)*

#### 2. Ensure the Source Language Pack Is Installed

Check which Tesseract languages are available:

```bash
tesseract --list-langs
```

If your source language (e.g. German, `deu`) is missing, download the `tessdata_best` (higher accuracy) or `tessdata_fast` model into your `tessdata` directory (for Homebrew on Intel macOS, `/usr/local/share/tessdata/`):

```bash
curl -fSL -o /usr/local/share/tessdata/deu.traineddata \
  https://github.com/tesseract-ocr/tessdata_best/raw/main/deu.traineddata
```

#### 3. Run OCR Preprocessing

```bash
ocrmypdf -l deu --deskew input.pdf input_ocr.pdf
```

Useful flags:
- `-l <lang>`: Source language code (e.g. `deu`, `fra`, or `deu+eng` for mixed-language documents).
- `--deskew`: Straightens slightly tilted scans for cleaner page images and better OCR accuracy.
- `--rotate-pages`: Add this if any pages are rotated 90°, 180°, or 270° (omit if all pages are already upright to save time and avoid rare false rotations).

---

## Translation Pipeline

`doclate` preserves visual layout and 1:1 page correspondence through five stages:

```text
Searchable, deskewed PDF (e.g. ocrmypdf output)
   │
   ▼
1. Ingest, Inspect & Render Pages
   │  Read page dimensions & OCR text; render each page to a high-res image
   ▼
2. Document-Wide Style & Glossary Pass
   │  Build a consistent terminology glossary & shared CSS typography profile
   ▼
3. Multimodal Page Translation & Layout Reconstruction (Gemini API)
   │  Send page image + OCR text + glossary/style → page-sized HTML/CSS (cached per page)
   ▼
4. Render & 1:1 Page-Fit Verification
   │  Render each HTML page at source dimensions; detect overflow & refit to stay 1:1
   ▼
5. Assemble Final English PDF
      Merge all 1:1 page-aligned PDF pages into the output English PDF
```

### Stage Details

1. **Ingest, Inspect & Render Pages**
   - Inspects the input PDF, verifies extractable text (warning if the PDF appears un-OCR'd and recommending `ocrmypdf`), and records exact page dimensions (e.g. A4, Letter) per page.
   - Renders each page to a high-resolution image for multimodal inspection by Gemini.
   - Optionally detects/crops non-text visual elements (figures, diagrams, stamps, signatures) so they can be placed back into the reconstructed page.

2. **Document-Wide Style & Glossary Pass**
   - Analyzes extracted text and representative sample pages up front to establish:
     - **Terminology glossary:** Consistent translations for domain-specific terms, names, and abbreviations across long documents.
     - **Shared visual style profile:** Common CSS conventions (margins, base font family/sizes, heading hierarchy, header/footer rules, table styling) so pages look cohesive rather than drifting visually from page to page.

3. **Multimodal Page Translation & Layout Reconstruction (Gemini API)**
   - Uses the official `google-genai` Python SDK (configured via `GEMINI_API_KEY`).
   - Sends each page's **image + extracted OCR text**, along with the glossary, shared stylesheet, and brief trailing context from the previous page (for sentences spanning page breaks).
   - Generates self-contained, page-sized **HTML/CSS** that faithfully replicates the source page's layout, tables, columns, borders, emphasis, numbering, and headers/footers in English.
   - Caches every page's artifacts in a deterministic cache directory (`~/.cache/doclate/<pdf-stem>-<content-hash>/`, respecting `$XDG_CACHE_HOME`) so interrupted runs resume automatically, modified input PDFs auto-invalidate, and individual pages can be inspected or regenerated.
   - Handles transient API errors and rate limits with exponential backoff.

4. **Render & 1:1 Page-Fit Verification**
   - Renders each page's HTML/CSS to a PDF page matching the exact dimensions of the corresponding source page.
   - Checks whether the rendered result spills onto more than one page (overflow); if it does, automatically tightens spacing/font sizing or triggers a targeted refit pass so **Page N in the English PDF stays strictly aligned 1:1 with Page N in the original**.

5. **Assemble Final English PDF**
   - Merges the verified individual English pages in order into a single searchable English PDF ready for side-by-side comparison with the source document.
