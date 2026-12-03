#!/usr/bin/env python3
"""book2epub: turn a PDF (scanned or digital) or a messy EPUB into a clean, reflowable EPUB.

PDF pages are read by a local vision model through Ollama, cross-checked against the PDF's
text layer (or Tesseract OCR), and assembled into chapters styled like the reference book.

  python book2epub.py book.pdf                       # writes book.epub + book.work/
  python book2epub.py book.pdf --pages 1-30          # quick trial on some pages
  python book2epub.py messy.epub -o clean.epub       # restyle an existing EPUB
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from b2e import assemble, bookcfg, pdfsrc, report, writer  # noqa: E402

TOOL_DIR = Path(__file__).resolve().parent
EPUBCHECK = TOOL_DIR / "tools" / "epubcheck-5.2.1" / "epubcheck.jar"


def parse_pages(spec: str, n: int):
    pages = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            pages.update(range(int(a) - 1, min(n, int(b))))
        else:
            pages.add(int(part) - 1)
    return {p for p in pages if 0 <= p < n}


def run_epubcheck(path: Path) -> str:
    java = shutil.which("java")
    if not java or not EPUBCHECK.exists():
        return "not run (java or epubcheck missing)"
    r = subprocess.run([java, "-jar", str(EPUBCHECK), str(path)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = (r.stdout + r.stderr).strip()
    problems = [l for l in out.splitlines() if l.startswith(("ERROR", "FATAL", "WARNING"))]
    if r.returncode == 0 and not problems:
        return "passed, no errors or warnings"
    return f"{len(problems)} problem(s):\n" + "\n".join(problems[:30])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="PDF or EPUB file")
    ap.add_argument("-o", "--output", help="output .epub (default: next to the input)")
    ap.add_argument("--work", help="work folder for cache, settings and report (default: <output>.work)")
    ap.add_argument("--model", default=os.environ.get("BOOK2EPUB_MODEL", "qwen3.5:9b"), help="Ollama vision model")
    ap.add_argument("--fallback-model", default=os.environ.get("BOOK2EPUB_FALLBACK", "auto"),
                    help="bigger model for pages the main model gets wrong: a name, 'auto' (largest other "
                         "vision model installed) or 'none'")
    ap.add_argument("--dpi", type=int, default=150, help="page image resolution for the model (default 150)")
    ap.add_argument("--pages", help="only these PDF pages, e.g. 1-30,45 (for trial runs)")
    ap.add_argument("--redo-pages", help="read these pages with the AI again, e.g. 40,41")
    ap.add_argument("--redo", action="store_true", help="read all pages with the AI again")
    ap.add_argument("--no-ai", action="store_true", help="don't call the AI; use cached readings only")
    ap.add_argument("--no-verify", action="store_true", help="skip the OCR cross-check")
    ap.add_argument("--title"), ap.add_argument("--subtitle"), ap.add_argument("--author")
    ap.add_argument("--cover", help="cover image file (jpg/png) instead of rendering a page")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    inp = Path(args.input).resolve()
    if not inp.exists():
        sys.exit(f"Not found: {inp}")
    out = Path(args.output).resolve() if args.output else inp.with_name(inp.stem + ("_clean" if inp.suffix.lower() == ".epub" else "") + ".epub")
    t0 = time.time()

    if inp.suffix.lower() == ".epub":
        from b2e import epubsrc
        book, notes = epubsrc.load(inp, title=args.title, author=args.author, subtitle=args.subtitle, cover=args.cover)
        writer.write_epub(book, out)
        for n in notes:
            print("  note:", n)
        print(f"Wrote {out}")
        print("epubcheck:", run_epubcheck(out))
        return

    work = Path(args.work).resolve() if args.work else out.with_name(out.stem + ".work")
    work.mkdir(parents=True, exist_ok=True)
    src = pdfsrc.PdfSource(inp, work)
    print(f"{inp.name}: {src.n} pages. Work folder: {work}")
    cfg = bookcfg.load_or_create(work, src, args.model, {
        "title": args.title, "subtitle": args.subtitle, "author": args.author, "cover_image": args.cover})
    only = parse_pages(args.pages, src.n) if args.pages else None
    plan = bookcfg.page_plan(cfg, src.n, only)
    print(f"Title: {cfg['title']} | Author: {cfg['author']} | "
          f"{'auto chapters' if cfg['chapters'] == 'auto' else str(len(cfg['chapters'])) + ' chapters'} | "
          f"{len(plan)} pages to use")

    if not args.no_ai:
        fb = args.fallback_model
        fb = None if fb.lower() == "none" else (pdfsrc.vlm.pick_fallback(args.model) if fb.lower() == "auto" else fb)
        try:
            if args.redo_pages:
                redo = parse_pages(args.redo_pages, src.n)
                pdfsrc.transcribe(src, {i: k for i, k in plan.items() if i in redo}, args.model, args.dpi,
                                  redo=True, verify=not args.no_verify, fallback=fb)
            pdfsrc.transcribe(src, plan, args.model, args.dpi, redo=args.redo, verify=not args.no_verify,
                              fallback=fb)
        except pdfsrc.vlm.VLMError as e:
            sys.exit(str(e))

    book, info = assemble.build_book(src, cfg, work, plan)
    writer.write_epub(book, out)
    check = run_epubcheck(out)
    rep, nflag = report.write_report(work, plan, info, out, check)
    mins = (time.time() - t0) / 60
    print(f"\nWrote {out}  ({mins:.1f} min)")
    print(f"epubcheck: {check}")
    print(f"Review: {rep}  ({nflag} page(s) to check)")
    if info["missing"]:
        print(f"WARNING: {len(info['missing'])} page(s) had no AI reading and used raw OCR text.")


if __name__ == "__main__":
    main()
