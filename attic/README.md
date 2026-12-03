# book2epub

Turns a PDF (scanned or digital) or a messy EPUB into a clean, reflowable EPUB with the same
structure and stylesheet as *Economic Policy* (Mises Institute / Sigil edition): one file per
chapter, chapter and section headings in the table of contents, linked footnotes, justified
text with 2em first-line indents, no fixed fonts, cover, title page, contents page.

Everything runs on this PC. Nothing is uploaded anywhere.

## Use

Drag a `.pdf` or `.epub` onto **book2epub.bat**, or:

```
python -I book2epub.py "book.pdf"                    -> book.epub + book.work\
python -I book2epub.py "book.pdf" --pages 1-30       trial run on some pages first
python -I book2epub.py "messy.epub"                  -> messy_clean.epub
```

A full book takes about 7 seconds per page (≈25 min for 200 pages). Page readings are cached in
the work folder, so running again is instant unless you ask for pages to be re-read.

## How PDFs are converted

1. Each page is rendered as an image and read by a local vision model (`qwen3.5:9b` in Ollama,
   on the Radeon GPU). It writes Markdown: paragraphs, headings, *italics*, block quotes, footnotes.
2. The reading is checked word by word against the PDF's own text layer, or Tesseract OCR if the
   PDF has none. Pages where whole lines are missing or extra are re-read at higher resolution;
   if they still disagree, they go on the review list.
3. Running headers and page numbers are removed, paragraphs and hyphenated words split across
   pages are rejoined, and footnotes are numbered per chapter and linked both ways.
4. Chapters come from the PDF's bookmarks (or from headings if there are none). Chapter titles
   are taken from the page itself when the bookmark has a typo.
5. The EPUB is written with `b2e/template/stylesheet.css` and validated with epubcheck.

## Fixing and "training"

Everything lives in the work folder (`<book>.work\`):

| File | What it does |
|---|---|
| `report.html` | Pages to check, with the page image and the disagreeing words. Start here. |
| `book.json` | Title, subtitle, author, cover page, chapters (start page, `kind`, in TOC or not), pages to skip. Edit and rerun. |
| `vlm\pNNNN.md` | What the AI read on page NNNN. |
| `edits\pNNNN.md` | Put a corrected copy of a page here; it always wins over the AI reading. |
| `corrections.txt` | `wrong => right` rules for this book. The one next to `book2epub.py` applies to every book. |

Chapter `kind`: `text` (prose), `plain` (keep lines, e.g. copyright page), `index` (one entry per
line, hanging indents), `skip` (leave out, e.g. the printed contents page).

Useful options: `--redo-pages 40,41` (read again), `--no-ai` (rebuild from cache only),
`--model NAME` (another Ollama vision model, e.g. a larger one for difficult scans),
`--dpi 200`, `--cover image.jpg`, `--title/--subtitle/--author`.

## EPUB input

Keeps text, italics and bold (including those set through CSS classes), links, footnotes,
images, lists, tables and the existing table of contents. Throws away the old fonts, sizes and
margins. EPUBs made from PDFs, where every printed line is its own paragraph, are detected
and repaired: lines are rejoined, running headers and page numbers removed, numbered headings
recovered. For those books, converting the original PDF gives better results if you have it.

## Requirements (already installed here)

Python 3 with PyMuPDF, Ollama with a vision model, Java (for epubcheck, in `tools\`),
Tesseract (scoop; English data in `tools\tessdata`) for PDFs without a text layer.
