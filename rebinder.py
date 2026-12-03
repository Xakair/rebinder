#!/usr/bin/env python3
"""rebinder: turn a PDF (scanned or digital) or a messy EPUB into a clean, reflowable EPUB.

PDF pages are read by GLM-OCR (llama.cpp, on the GPU) with PP-DocLayoutV3 layout detection (CPU),
then assembled into chapters styled like the reference book. No text layer is needed.

Examples:
  python rebinder.py book.pdf                       convert a PDF to book.epub
  python rebinder.py book.pdf --pages 1-30          try the first 30 pages
  python rebinder.py book.pdf --report              also write an OCR review report
  python rebinder.py book.pdf --no-ocr --report     rebuild and generate a report from cached OCR
  python rebinder.py book.pdf --redo-pages 40,41    read pages 40 and 41 again
  python rebinder.py messy.epub                     restyle as messy_clean.epub
  python rebinder.py book.pdf --stylesheet my.css   use a custom EPUB stylesheet

Run python install.py to set up the conversion tools.
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
VENV = TOOL_DIR / "tools" / "venv"
VENV_PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
EPUBCHECK = TOOL_DIR / "tools" / "epubcheck-5.2.1" / "epubcheck.jar"


def use_tool_python():
    """Re-run this script with tools/venv's Python unless that's already the one running."""
    if Path(sys.prefix).resolve() == VENV.resolve():
        return
    if not VENV_PY.exists():
        sys.exit("rebinder is not installed yet. Run:  python install.py")
    try:
        sys.exit(subprocess.call([str(VENV_PY), "-I", str(Path(__file__).resolve()), *sys.argv[1:]]))
    except KeyboardInterrupt:
        sys.exit(130)


sys.path.insert(0, str(TOOL_DIR))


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
    """Optional validation with the W3C's epubcheck (Java). Install with: python install.py --epubcheck"""
    java = shutil.which("java")
    if not EPUBCHECK.exists():
        return "not installed (python install.py --epubcheck)"
    if not java:
        return "Java not found"
    r = subprocess.run([java, "-jar", str(EPUBCHECK), str(path)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = (r.stdout + r.stderr).strip()
    problems = [l for l in out.splitlines() if l.startswith(("ERROR", "FATAL", "WARNING"))]
    if r.returncode == 0 and not problems:
        return "passed, no errors or warnings"
    return f"{len(problems)} problem(s):\n" + "\n".join(problems[:30])


def main():
    ap = argparse.ArgumentParser(prog="rebinder.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="PDF or EPUB file")
    ap.add_argument("-o", "--output", help="output .epub (default: next to the input)")
    ap.add_argument("--work", help="work folder for cache, settings and report (default: <output>.work)")
    ap.add_argument("--pages", help="only these PDF pages, e.g. 1-30,45 (trial runs)")
    ap.add_argument("--redo-pages", help="read these pages again, e.g. 40,41")
    ap.add_argument("--redo", action="store_true", help="read all pages again")
    ap.add_argument("--no-ocr", action="store_true", help="don't read pages; use cached readings only")
    ap.add_argument("--report", action="store_true",
                    help="write report.html with OCR differences and page images (PDF input only)")
    ap.add_argument("--epubcheck", action="store_true",
                    help="validate the EPUB with epubcheck (needs Java; install with: python install.py --epubcheck)")
    ap.add_argument("--device", default=os.environ.get("REBINDER_DEVICE"),
                    help="llama.cpp device for GLM-OCR, e.g. Vulkan0 (default: llama.cpp picks the GPU)")
    ap.add_argument("--title", help="set the book title")
    ap.add_argument("--subtitle", help="set the book subtitle")
    ap.add_argument("--author", help="set the book author")
    ap.add_argument("--cover", help="cover image file (jpg/png) instead of rendering the first page")
    ap.add_argument("--stylesheet", type=Path, metavar="CSS", help="use a custom UTF-8 CSS file in the output EPUB")
    args = ap.parse_args()
    inp = Path(args.input).resolve()
    is_epub = inp.suffix.lower() == ".epub"
    if is_epub and args.report:
        ap.error("--report requires PDF input")
    stylesheet = None
    if args.stylesheet is not None:
        try:
            stylesheet = args.stylesheet.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            ap.error(f"cannot read stylesheet {args.stylesheet}: {exc}")
    use_tool_python()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if not inp.exists():
        sys.exit(f"Not found: {inp}")
    out = Path(args.output).resolve() if args.output else inp.with_name(inp.stem + ("_clean" if is_epub else "") + ".epub")
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    if is_epub:
        from b2e import epubsrc, writer
        book, notes = epubsrc.load(inp, title=args.title, author=args.author, subtitle=args.subtitle, cover=args.cover)
        writer.write_epub(book, out, stylesheet=stylesheet)
        for n in notes:
            print("  note:", n)
        print(f"Wrote {out}")
        if args.epubcheck:
            print("epubcheck:", run_epubcheck(out))
        return

    from b2e import assemble, bookcfg, glm, pdfsrc, progress, writer
    work = Path(args.work).resolve() if args.work else out.with_name(out.stem + ".work")
    work.mkdir(parents=True, exist_ok=True)
    src = pdfsrc.PdfSource(inp, work)
    print(f"{inp.name}: {src.n} pages. Work folder: {work}")
    cfg = bookcfg.load_or_create(work, src, {
        "title": args.title, "subtitle": args.subtitle, "author": args.author, "cover_image": args.cover})
    only = parse_pages(args.pages, src.n) if args.pages else None
    plan = bookcfg.page_plan(cfg, src.n, only)
    print(f"{'auto chapters' if cfg['chapters'] == 'auto' else str(len(cfg['chapters'])) + ' chapters (from bookmarks)'}"
          f" | {len(plan)} pages to use")

    cover = cfg.get("cover_page", 1) - 1
    if not args.no_ocr:
        try:
            redo = parse_pages(args.redo_pages, src.n) if args.redo_pages else set()
            todo = set(plan) | redo | ({cover} if not cfg.get("titlepage_read", True) else set())
            glm.read_pages(inp, work, todo, redo=set(todo) if args.redo else redo,
                           device=args.device)
        except glm.GLMError as e:
            sys.exit(f"GLM-OCR: {e}")
        except KeyboardInterrupt:
            sys.exit("\nStopped. Pages read so far are cached; run the same command to continue.")
    glm.refresh_geometry(inp, work, plan)
    bookcfg.fill_from_titlepage(work, cfg, src, pdfsrc.load_rec(work, cover))
    print(f"Title: {cfg['title']} | Author: {cfg['author']}")

    with progress.step("Assembling chapters and writing EPUB"):
        book, info = assemble.build_book(src, cfg, work, plan)
        bookcfg.save(work, cfg)
        writer.write_epub(book, out, stylesheet=stylesheet)
    check = None
    if args.epubcheck:
        with progress.step("Checking with epubcheck"):
            check = run_epubcheck(out)
    print(f"\nWrote {out}  ({(time.time() - t0) / 60:.1f} min)")
    if check:
        print(f"epubcheck: {check}")
    if args.report:
        from b2e import report
        with progress.step("Writing review report"):
            rep, nflag = report.write_report(work, src, plan, info, out, check)
        print(f"Review: {rep}  ({nflag} page(s) to check)")
    if info["missing"]:
        print(f"WARNING: {len(info['missing'])} page(s) have no reading yet (run without --no-ocr).")


if __name__ == "__main__":
    main()
