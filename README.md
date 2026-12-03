# rebinder

Turn a scanned book PDF into a clean, reflowable EPUB. It runs locally on your GPU, and nothing is uploaded.

I use Rebinder to convert PDFs into reflowable EPUBs so I can read them comfortably on my Kindle.

## Before and after

![A paragraph from Planning for Freedom split across two scanned PDF pages on the left and reflowed as one paragraph in the EPUB on the right](assets/planning-for-freedom-comparison.png)

## Get started

You need Python 3 and a GPU:
- **Windows and Linux:** any recent AMD, NVIDIA or Intel GPU (Vulkan).
- **macOS:** Apple Silicon (Metal).

The installer targets Linux and macOS, but installation and conversion are unverified on both platforms.

[uv](https://docs.astral.sh/uv/) is recommended but optional.

**1. Install** (about 2.7 GB):

```
python install.py
```

**2. Convert a book:**

```
python rebinder.py "my book.pdf"
```

You get `my book.epub` next to the PDF. A 200-page book takes about 6 minutes, and a progress bar shows how far along it is.

On Windows you can also drag a PDF onto `drop-book-here.bat`.

## What the installer installs

| Location | Contents |
| --- | --- |
| `tools/venv/` | Python virtual environment with PyTorch, `glmocr[selfhosted]`, PyMuPDF, and their dependencies. Windows and Linux use CPU-only PyTorch. |
| `tools/models/glm-ocr/` | GLM-OCR Q8_0 and its vision projector, both GGUF files (about 1.4 GB combined). |
| `tools/models/pp-doclayoutv3/` | PP-DocLayoutV3 model and configuration for page layout detection (about 130 MB). |
| `tools/llama.cpp/` | llama.cpp build b12966, including `llama-server` and its bundled libraries. The installer selects Vulkan for Windows and Linux and Metal for macOS. |
| `tools/epubcheck-5.2.1/` | EPUBCheck 5.2.1, installed only with `python install.py --epubcheck`. |

An existing `uv` can fetch Python 3.12 for the virtual environment if needed. Otherwise the installer uses the Python that runs it. Install `uv`, GPU drivers, or Java separately if needed. Java is required only when running EPUBCheck.

## Check and fix

To review OCR differences alongside the scans, generate the optional HTML report.

```
python rebinder.py "my book.pdf" --report
```

Open `my book.work/report.html`. If you've already converted the book, add `--no-ocr` to reuse the cached readings.

| To fix | Do this |
|---|---|
| A page | Copy `glm/p0042.md` to `edits/p0042.md` in the work folder and correct it |
| A word that's wrong everywhere | Add `wrong => right` to `corrections.txt` in the book's work folder |
| Title, author or chapters | Edit `book.json` |

Then rebuild in seconds without re-reading the scans:

```
python rebinder.py "my book.pdf" --no-ocr
```

## Useful options

```
--pages 1-30          try a few pages first
--redo-pages 40,41    re-read pages
-o out/book.epub      choose the output path
--title --author      set the metadata
--report              write the optional OCR review report for a PDF
--epubcheck           validate the EPUB (optional; needs Java and: python install.py --epubcheck)
```

Run `python rebinder.py --help` (or `-h`) for all options and examples. Messy EPUBs work as input too.
