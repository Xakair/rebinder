# rebinder

Turn a scanned book PDF into a clean, reflowable EPUB. It runs locally on your GPU, and nothing is uploaded.

I use Rebinder to convert PDFs into reflowable EPUBs so I can read them comfortably on my Kindle.

## Before and after

![A paragraph from Planning for Freedom split across two scanned PDF pages on the left and reflowed as one paragraph in the EPUB on the right](assets/planning-for-freedom-comparison.png)

## System requirements for PDF conversion

- **Python:** Python 3.12 recommended. [uv](https://docs.astral.sh/uv/) is optional and can install Python 3.12 for Rebinder.
- **GPU:** A Vulkan-capable AMD, NVIDIA, or Intel GPU on Windows or Linux, or Apple Silicon with Metal on macOS.
- **GPU memory:** Budget about 4 GiB of free GPU memory for GLM-OCR. This estimate uses the default four-page concurrency. A 6 GB dedicated GPU gives you room for desktop use. A 4 GB card has not been tested.
- **Storage:** Allow at least 3 GB for the tools and models, plus space for your books and OCR cache.

Installation and conversion on Linux and macOS are unverified.

## Get started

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

## Customize the EPUB stylesheet

Edit [the bundled stylesheet](b2e/template/stylesheet.css) to change the default appearance of future conversions. You can also copy it, adjust the typography or spacing, and use that copy for one conversion.

```
python rebinder.py "my book.pdf" --stylesheet "my style.css"
```

The option also works with EPUB input. Use a self-contained UTF-8 CSS file, since Rebinder embeds the stylesheet itself. To restyle a PDF you've already converted, add `--no-ocr` to reuse the cached text.

## Useful options

```
--pages 1-30          try a few pages first
--redo-pages 40,41    re-read pages
-o out/book.epub      choose the output path
--title --author      set the metadata
--stylesheet FILE     use custom CSS in the output EPUB
--report              write the optional OCR review report for a PDF
--epubcheck           validate the EPUB (optional; needs Java and: python install.py --epubcheck)
```

Run `python rebinder.py --help` (or `-h`) for all options and examples. Messy EPUBs work as input too.
