"""GLM-OCR page reader.

Each page gets:
  * a layout pass (PP-DocLayoutV3, CPU): labelled boxes in reading order
    (header, number, text, paragraph_title, doc_title, footnote, ...);
  * one full-page GLM-OCR reading: the best text (keeps em dashes, rarely skips anything);
  * one GLM-OCR reading per box: used to find which part of the full-page text belongs to which box,
    and as the text of a box the full-page reading missed.

GLM-OCR runs in llama.cpp's llama-server (Vulkan, any GPU). Readings are cached in work/glm/pNNNN.json.
"""
import base64
import io
import json
import os
import re
import socket
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image

from . import progress
from .common import ends_terminal

TOOL_DIR = Path(__file__).resolve().parent.parent
TOOLS = TOOL_DIR / "tools"
LLAMA_DIR = TOOLS / "llama.cpp"
LLAMA_SERVER = LLAMA_DIR / ("llama-server.exe" if os.name == "nt" else "llama-server")
GLM_MODEL = TOOLS / "models" / "glm-ocr" / "GLM-OCR-Q8_0.gguf"
GLM_MMPROJ = TOOLS / "models" / "glm-ocr" / "mmproj-GLM-OCR-Q8_0.gguf"
LAYOUT_MODEL = TOOLS / "models" / "pp-doclayoutv3"

PROMPT = "Text Recognition:"
FULL_DPI = 150          # full-page reading (benchmarked: 0.12% word error on Planning for Freedom)
LAYOUT_DPI = 200        # layout boxes and box crops
SLOTS = 4               # parallel sequences in llama-server = pages read at once

DROP = {"header", "footer", "number", "header_image", "footer_image", "aside_text"}
NO_TEXT = {"image", "chart", "seal"}
NOTE = {"footnote", "vision_footnote"}


class GLMError(Exception):
    pass


# ---------------------------------------------------------------- llama-server
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def best_device():
    """The GPU with the most memory (e.g. the graphics card, not the CPU's integrated GPU), or None."""
    try:
        out = subprocess.run([str(LLAMA_SERVER), "--list-devices"], capture_output=True, text=True, timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    devs = [(int(m[2]), m[1]) for m in re.finditer(r"^\s+(\S+): .*?\((\d+) MiB", out, re.M)]
    return max(devs)[1] if devs else None


class Server:
    """llama-server with GLM-OCR on the GPU; started and stopped by the CLI."""

    def __init__(self, log_file: Path, device=None):
        for f in (LLAMA_SERVER, GLM_MODEL, GLM_MMPROJ):
            if not f.exists():
                raise GLMError(f"Missing {f}. Run: python install.py")
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.log = open(log_file, "w", encoding="utf-8")
        cmd = [str(LLAMA_SERVER), "-m", str(GLM_MODEL), "--mmproj", str(GLM_MMPROJ),
               "--host", "127.0.0.1", "--port", str(self.port), "-ngl", "99", "-c", str(8192 * SLOTS),
               "-np", str(SLOTS), "--temp", "0", "--no-webui", "--alias", "glm-ocr"]
        device = device or best_device()
        if device:
            cmd += ["--device", device]
        self.device = device
        self.proc = subprocess.Popen(cmd, stdout=self.log, stderr=subprocess.STDOUT,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        t0 = time.time()
        while True:
            try:
                with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
                    if json.load(r).get("status") == "ok":
                        break
            except (OSError, ValueError):
                pass
            if self.proc.poll() is not None or time.time() - t0 > 180:
                self.close()
                raise GLMError(f"llama-server did not start; see {log_file}")
            time.sleep(0.5)

    def ocr(self, png: bytes, max_tokens=4096) -> dict:
        body = {"model": "glm-ocr", "temperature": 0, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}},
                    {"type": "text", "text": PROMPT}]}]}
        req = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    res = json.load(r)
                ch = res["choices"][0]
                return {"text": ch["message"]["content"] or "", "cut": ch.get("finish_reason") == "length"}
            except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
                if attempt == 2 or self.proc.poll() is not None:
                    raise GLMError(f"GLM-OCR request failed: {e}")
                time.sleep(2)

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.log.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


# ---------------------------------------------------------------- layout
class Layout:
    def __init__(self, threads=8):
        import os
        import warnings
        os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        os.environ.setdefault("HF_HUB_OFFLINE", "1" if LAYOUT_MODEL.exists() else "0")
        warnings.filterwarnings("ignore")
        import torch
        import transformers
        transformers.logging.set_verbosity_error()
        transformers.logging.disable_progress_bar()
        import yaml
        import glmocr
        from glmocr.config import LayoutConfig
        from glmocr.layout.layout_detector import PPDocLayoutDetector
        torch.set_num_threads(threads)
        defaults = yaml.safe_load((Path(glmocr.__file__).parent / "config.yaml").read_text("utf-8"))
        d = dict(defaults["pipeline"]["layout"])
        labels = list(d["id2label"].values())
        d.update(model_dir=str(LAYOUT_MODEL if LAYOUT_MODEL.exists() else d["model_dir"]), device="cpu",
                 batch_size=1, label_task_mapping={"text": labels})   # keep every label; we decide what to drop
        self.det = PPDocLayoutDetector(LayoutConfig(**d))
        self.det.start()
        self.lock = threading.Lock()

    def detect(self, img: Image.Image):
        with self.lock:
            res, _ = self.det.process([img])
        return [{"label": r["label"], "score": round(r["score"], 3), "bbox": r["bbox_2d"]} for r in res[0]]


# ---------------------------------------------------------------- reading a page
def _png(img: Image.Image) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def _render(page, dpi) -> Image.Image:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _line_lefts(ink: np.ndarray, box, W, H):
    """Left edge (px) of each text line inside a box: [(top_row, left_col), ...]."""
    x0, y0, x1, y1 = (int(round(v * s / 1000)) for v, s in zip(box, (W, H, W, H)))
    x0, y0 = max(0, x0 - 6), max(0, y0 - 2)
    sub = ink[y0:y1 + 2, x0:x1 + 6]
    if sub.size == 0:
        return []
    counts = sub.sum(axis=1)
    rows = counts > max(2, 0.02 * sub.shape[1])          # descenders can touch the next line's ascenders
    lines, start = [], None
    for y, on in enumerate(list(rows) + [False]):
        if on and start is None:
            start = y
        elif not on and start is not None:
            if y - start >= 4:                       # ignore specks
                cols = np.nonzero(sub[start:y].any(axis=0))[0]
                lines.append((y0 + start, x0 + int(cols[0])))
            start = None
    return lines


def page_geometry(img: Image.Image, regions):
    """First-line indent of the first body box (None if the page does not start with a paragraph),
    plus the indent of every text box (for future use)."""
    gray = np.asarray(img.convert("L"))
    ink = gray < 140
    H, W = gray.shape
    lefts = {}
    for n, r in enumerate(regions):
        if r["label"] == "text":
            lefts[n] = _line_lefts(ink, r["bbox"], W, H)
    all_left = sorted(l for ls in lefts.values() for _, l in ls[1:]) or \
        sorted(l for ls in lefts.values() for _, l in ls)
    if not all_left:
        return None, {}
    margin = all_left[len(all_left) // 3]
    tol = 0.018 * W
    ind = {n: (ls[0][1] - margin) > tol for n, ls in lefts.items() if len(ls) >= 2 or ls and ls[0][1] - margin > tol}
    content = [n for n, r in enumerate(regions) if r["label"] not in DROP | NO_TEXT]
    first = content[0] if content else None
    if first is None or regions[first]["label"] != "text":
        return None, ind
    return ind.get(first), ind


GEOM_VERSION = 3


def refresh_geometry(pdf_path, work: Path, pages):
    """Re-measure indents of cached pages after a change to page_geometry (no OCR needed)."""
    doc = None
    for i in pages:
        f = work / "glm" / f"p{i + 1:04d}.json"
        if not f.exists():
            continue
        rec = json.loads(f.read_text("utf-8"))
        if rec.get("blank") or rec.get("geom_v") == GEOM_VERSION:
            continue
        doc = doc or pymupdf.open(str(pdf_path))
        rec["indent"], rec["box_indent"] = page_geometry(_render(doc[i], LAYOUT_DPI), rec["regions"])
        rec["geom_v"] = GEOM_VERSION
        f.write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")


def read_page(server: Server, layout: Layout, doc, i: int) -> dict:
    t0 = time.time()
    page = doc[i]
    img = _render(page, LAYOUT_DPI)
    regions = layout.detect(img)
    rec = {"page": i + 1, "regions": regions, "full": "", "full_cut": False}
    if not any(r["label"] not in NO_TEXT for r in regions):
        rec.update(blank=True, seconds=round(time.time() - t0, 1))
        return rec
    W, H = img.size
    for r in regions:
        if r["label"] in NO_TEXT:
            continue
        x0, y0, x1, y1 = r["bbox"]
        crop = img.crop((max(0, x0 * W / 1000 - 6), max(0, y0 * H / 1000 - 6),
                         min(W, x1 * W / 1000 + 6), min(H, y1 * H / 1000 + 6)))
        out = server.ocr(_png(crop))
        r["text"] = out["text"].strip()
    full = server.ocr(_png(_render(page, FULL_DPI)))
    rec["full"], rec["full_cut"] = full["text"].strip(), full["cut"]
    rec["indent"], rec["box_indent"] = page_geometry(img, regions)
    rec["geom_v"] = GEOM_VERSION
    rec["seconds"] = round(time.time() - t0, 1)
    return rec


def read_pages(pdf_path, work: Path, pages, redo=(), device=None, log=print):
    """Read `pages` (0-based indexes) that are not cached yet, plus those in `redo`.
    Starts llama-server for the run and stops it afterwards."""
    out = work / "glm"
    out.mkdir(parents=True, exist_ok=True)
    todo = [i for i in sorted(pages) if i in redo or not (out / f"p{i + 1:04d}.json").exists()]
    if not todo:
        log("All pages already read (cached).")
        return
    docs = threading.local()

    def job(i):
        if not hasattr(docs, "d"):
            docs.d = pymupdf.open(str(pdf_path))        # pymupdf documents are not thread-safe
        rec = read_page(server, layout, docs.d, i)
        (out / f"p{i + 1:04d}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")
        (out / f"p{i + 1:04d}.md").write_text(page_markdown(rec, "text"), "utf-8")
        return rec

    with progress.step("Loading layout model"):
        layout = Layout()
    with progress.step("Starting GLM-OCR (llama-server)"):
        server = Server(work / "llama-server.log", device)
    log(f"  GPU: {server.device or 'chosen by llama.cpp'}")
    pool = ThreadPoolExecutor(SLOTS)
    bar = progress.Bar(len(todo), "Reading pages")
    try:
        for fut in as_completed([pool.submit(job, i) for i in todo]):
            rec = fut.result()
            if rec.get("blank"):
                bar.note(f"page {rec['page']}: blank")
            elif rec.get("full_cut"):
                bar.note(f"page {rec['page']}: full-page reading was cut off (use --report to review)")
            bar.update(note=f"p.{rec['page']}")
    finally:
        bar.close()
        pool.shutdown(wait=True, cancel_futures=True)     # Ctrl+C: finish the pages in flight, drop the rest
        server.close()


# ---------------------------------------------------------------- box text from the full-page reading
TOK = re.compile(r"[^\W_]+")
_LATEX_SUP = re.compile(r"\$\s*\^\s*\{\s*([^{}$]*?)\s*\}\s*\$")
_SUPERSCRIPTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def clean_box_text(t: str) -> str:
    """Tidy a per-box reading (only used where the full-page reading is missing)."""
    t = re.sub(r"^#+\s*", "", t.strip())
    t = re.sub(r"\$(?!\s*\^)([^$\n]{1,40})\$", r"\1", t)          # inline LaTeX other than superscripts
    lines = []
    for line in t.split("\n"):                         # the model sometimes repeats a line
        if not (lines and line.strip() and line.strip() == lines[-1].strip()):
            lines.append(line)
    t = "\n".join(lines)
    t = re.sub(r"(?<=\w) - (?=\w)", "—", t)           # box readings print em dashes as ' - '
    return t


def assign_full_text(full: str, regions):
    """Split the full-page reading into the boxes. Returns {region_index: text} for the boxes the
    full-page reading covers; the others keep their own box reading."""
    ftok = list(TOK.finditer(full))
    btok, owner = [], []
    for n, r in enumerate(regions):
        for m in TOK.finditer(clean_box_text(r.get("text") or "")):
            btok.append(m[0].lower())
            owner.append(n)
    if not ftok or not btok:
        return {}
    sm = SequenceMatcher(None, [m[0].lower() for m in ftok], btok, autojunk=False)
    fown = [None] * len(ftok)
    hits = Counter()
    for a, b, size in sm.get_matching_blocks():
        for k in range(size):
            fown[a + k] = owner[b + k]
            hits[owner[b + k]] += 1
    total = Counter(owner)
    good = {n for n in total if hits[n] >= max(1, 0.6 * total[n])}
    fown = [o if o in good else None for o in fown]
    missing_text = [" ".join(btok[k] for k in range(len(btok)) if owner[k] == n) for n in total if n not in good]

    # unmatched stretches of the full reading: give them to a neighbouring box
    k = 0
    while k < len(fown):
        if fown[k] is not None:
            k += 1
            continue
        j = k
        while j < len(fown) and fown[j] is None:
            j += 1
        prev = fown[k - 1] if k > 0 else None
        nxt = fown[j] if j < len(fown) else None
        run = " ".join(m[0].lower() for m in ftok[k:j])
        dup = j - k > 3 and any(SequenceMatcher(None, run, t, autojunk=False).ratio() > 0.5 for t in missing_text)
        if dup or (prev is None and nxt is None):
            fill = [None] * (j - k)                    # text of a box that falls back to its own reading
        elif prev is None or (nxt is not None and prev != nxt and "\n" in full[ftok[k - 1].end():ftok[k].start()]):
            fill = [nxt] * (j - k)
        elif nxt is None or prev == nxt:
            fill = [prev] * (j - k)
        else:                                          # between two boxes: split at a line break if there is one
            cut = j - k
            for q in range(k, j):
                if "\n" in full[ftok[q].end():ftok[q + 1].start()]:
                    cut = q + 1 - k
            fill = [prev] * cut + [nxt] * (j - k - cut)
        fown[k:j] = fill
        k = j

    # cut the full text between tokens owned by different boxes: at the first line break; without one,
    # punctuation glued to the left word stays left and an opening quote goes right
    pieces = {}
    seg_start, cur = 0, fown[0]
    for q in range(1, len(ftok) + 1):
        if q < len(ftok) and fown[q] == cur:
            continue
        if q < len(ftok):
            end = ftok[q - 1].end()
            gap = full[end:ftok[q].start()]
            nl = gap.find("\n")
            if nl >= 0:
                cut = end + nl
            else:
                m = re.match(r"(\S*)(\s*)", gap)
                cut = end + (len(m[1]) + len(m[2]) if m[2] else len(gap))
        else:
            cut = len(full)
        if cur is not None:
            pieces.setdefault(cur, []).append(full[seg_start:cut].strip())
        seg_start, cur = cut, (fown[q] if q < len(ftok) else None)
    return {n: "\n".join(p for p in ps if p) for n, ps in pieces.items()}


def _noacc(w):
    return "".join(c for c in unicodedata.normalize("NFD", w) if not unicodedata.combining(c)).lower()


def take_box_word(a: str, b: str) -> bool:
    """Full-page word a vs box word b for the same spot. The full-page reading has more context and
    'corrects' printed spellings (awkard -> awkward, plan -> plain); the box crops are read at higher
    resolution and stay closer to the letters, but drop accents. So: letters differ -> box word."""
    return (a.isalpha() and b.isalpha() and len(a) >= 3 and _noacc(a) != _noacc(b)
            and SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.75)


def prefer_box_spelling(full_t: str, box_t: str) -> str:
    fm = list(TOK.finditer(full_t))
    bm = list(TOK.finditer(clean_box_text(box_t or "")))
    if not fm or not bm:
        return full_t
    sm = SequenceMatcher(None, [m[0].lower() for m in fm], [m[0].lower() for m in bm], autojunk=False)
    out, last = [], 0
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "replace" and i2 - i1 == 1 and j2 - j1 == 1 and take_box_word(fm[i1][0], bm[j1][0]):
            out += [full_t[last:fm[i1].start()], bm[j1][0]]
            last = fm[i1].end()
    return "".join(out) + full_t[last:]


def disagreements(rec: dict):
    """Where the full-page reading and the per-box readings differ (by words, ignoring punctuation).
    Returns (agreement ratio, [(full-page words, box words, which one the book uses)])."""
    if rec.get("blank"):
        return None, []
    a = [m[0].lower() for m in TOK.finditer(rec.get("full", ""))]
    b = [m[0].lower() for r in rec["regions"] if r["label"] not in DROP
         for m in TOK.finditer(clean_box_text(r.get("text") or ""))]
    if not a and not b:
        return None, []
    sm = SequenceMatcher(None, a, b, autojunk=False)
    diffs = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or "".join(a[i1:i2]) == "".join(b[j1:j2]):
            continue
        box = op == "replace" and i2 - i1 == 1 and j2 - j1 == 1 and take_box_word(a[i1], b[j1])
        diffs.append((" ".join(a[i1:i2]), " ".join(b[j1:j2]), "box" if box else "full"))
    return round(sm.ratio(), 4), diffs


# ---------------------------------------------------------------- page -> markdown for the assembler
_MARK = r"\*{1,4}|†|‡|§|¶"
_PH = re.compile("\x03([^\x04]*)\x04")                # superscript placeholder


def _superscripts(t: str) -> str:
    t = _LATEX_SUP.sub(lambda m: "\x03" + m[1] + "\x04", t)
    return re.sub(r"(?<=\S)([⁰¹²³⁴⁵⁶⁷⁸⁹]+)", lambda m: "\x03" + m[1].translate(_SUPERSCRIPTS) + "\x04", t)


def _split_notes(lines, numbered):
    """Footnote lines -> [(mark or None, text)]; a line that starts with a printed mark starts a note."""
    notes = []
    for s in (l.strip() for l in lines):
        if not s:
            continue
        m = re.match(rf"^({_MARK})\s*(?=\S)(.*)$", s)
        if m:
            mark, rest = m[1], m[2]
            if mark[0] == "*" and rest.endswith(mark) and rest.count("*") == len(mark):
                rest = rest[:-len(mark)]                # '*Note text.*': mark + a stray closing star
            elif mark == "*" and rest.count("*") % 2 == 1:
                mark = None                             # '*Title* rest': italics, not a mark
            if mark:
                notes.append((mark, rest))
                continue
        m = re.match(r"^(\d{1,3})[.)]?\s+(\S.*)$", s)
        if m and m[1] in numbered:
            notes.append((m[1], m[2]))
            continue
        if notes:
            notes[-1] = (notes[-1][0], notes[-1][1] + " " + s)
        else:
            notes.append((None, s))
    return notes


def page_markdown(rec: dict, kind: str) -> str:
    """Markdown in the form assemble.parse_md expects: '#'/'##' headings, blank-line separated
    paragraphs, printed footnote marks left in the text, '[^key]: note' definitions at the end."""
    if rec.get("blank"):
        return ""
    regions = rec["regions"]
    fulltext = assign_full_text(rec.get("full", ""), regions)
    body, notes = [], []
    prev_text = -1                                      # index in body of the last plain text block
    words = lambda s: " ".join(m[0].lower() for m in TOK.finditer(s or ""))
    for n, r in enumerate(regions):
        lab = r["label"]
        if lab in DROP or lab in NO_TEXT:
            continue
        t = fulltext.get(n)
        if t is None:
            t = clean_box_text(r.get("text") or "")
            # overlapping boxes: a line the neighbouring box already has
            w = words(t)
            if w and any(w in words(fulltext.get(k)) for k in (n - 1, n + 1)):
                continue
        else:
            t = prefer_box_spelling(re.sub(r"^#+\s*", "", t), r.get("text"))
        t = _superscripts(t).strip()
        t = re.sub(r"(?<=\w)[ \t]*—[ \t]*(?=[\w“\"‘'])", "—", t)    # closed em dashes, as printed
        if not t:
            continue
        if lab in NOTE:
            notes.append(_PH.sub(lambda m: m[1], t))
        elif lab in ("doc_title", "paragraph_title"):
            hashes = "# " if lab == "doc_title" else "## "
            lines = [l.strip() for l in t.split("\n") if l.strip()]
            if len(lines) > 1 and re.fullmatch(r"([IVXLC]+|\d+|[A-Z])\.?", lines[0]):
                body.append(hashes + lines.pop(0))      # chapter label printed on its own line ('I')
            body.append(hashes + " ".join(" ".join(lines).split()))
        else:
            prev = body[-1] if body and prev_text == len(body) - 1 else None
            bi = rec.get("box_indent") or {}
            indents = any(bi.values())
            if kind == "text" and prev is not None and (
                    re.match(r"^[\W\d_]*[a-zà-ÿ][^\W\d_]", t)  # next box starts with a lower-case word
                    or re.search(r"[^\W\d_]-$", prev)
                    or indents and len(prev) > 100 and bi.get(str(n), bi.get(n)) is False
                    and not ends_terminal(prev)):
                body[-1] = prev + "\n" + t                # the layout split one paragraph into two boxes
            else:
                body.append(t)
            prev_text = len(body) - 1
            continue
        prev_text = -1
    text = "\n\n".join(body)
    # numbered footnotes: a superscript number in the body + a note that starts with that number
    starts = {m[1] for t in notes for m in re.finditer(r"(?m)^(\d{1,3})[.)]?\s+\S", t)}
    numbered = {m[1] for m in _PH.finditer(text) if m[1] in starts}
    text = _PH.sub(lambda m: f"[^{m[1]}]" if m[1] in numbered else m[1], text)
    defs, sym = [], 0
    for mark, t in _split_notes("\n".join(notes).split("\n"), numbered):
        if mark is None:
            key = "cont"                                # continues a note from the previous page
        elif mark in numbered:
            key = mark
        else:
            sym += 1
            key = f"s{sym}"
            # the mark printed at the start of entries ('*Epistemological Problems ...'): link those too
            esc_mark = re.escape(mark)
            lead = re.compile(rf"(?m)^{esc_mark}(?=[^\s*])(?=[^\n*]*$)")
            if not re.search(rf"(?<=[^\s*]){esc_mark}(?!\*)", text) and lead.search(text):
                text = lead.sub(f"[^{key}]", text)
        defs.append(f"[^{key}]: {' '.join(t.split())}")
    return text + ("\n\n" + "\n".join(defs) if defs else "")
