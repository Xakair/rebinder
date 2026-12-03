"""PDF input: page images, reference text (PDF text layer or Tesseract) and page geometry."""
import csv
import io
import json
import os
import shutil
import statistics
import subprocess
from difflib import SequenceMatcher
from pathlib import Path

import pymupdf

from . import vlm
import re

from .common import is_page_number, norm_tokens

TOOL_DIR = Path(__file__).resolve().parent.parent
TESSDATA = TOOL_DIR / "tools" / "tessdata"


def find_tesseract():
    exe = shutil.which("tesseract")
    if exe:
        return exe
    for p in (r"C:\Program Files\Tesseract-OCR\tesseract.exe",
              os.path.expanduser(r"~\scoop\apps\tesseract\current\tesseract.exe")):
        if os.path.exists(p):
            return p
    return None


class PdfSource:
    def __init__(self, path, work: Path):
        self.path = Path(path)
        self.doc = pymupdf.open(str(path))
        self.work = work
        self.n = len(self.doc)
        self.tesseract = find_tesseract()
        self._ref_cache = {}
        for d in ("img", "ocr", "vlm", "edits"):
            (work / d).mkdir(parents=True, exist_ok=True)

    # ---------- images ----------
    def render(self, i: int, dpi: int) -> bytes:
        f = self.work / "img" / f"p{i + 1:04d}_{dpi}.png"
        if f.exists():
            return f.read_bytes()
        png = self.doc[i].get_pixmap(dpi=dpi).tobytes("png")
        f.write_bytes(png)
        return png

    def render_jpeg(self, i: int, height=1600) -> bytes:
        page = self.doc[i]
        zoom = height / page.rect.height
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
        return pix.tobytes("jpg", jpg_quality=88)

    def is_blank(self, i: int) -> bool:
        page = self.doc[i]
        if len(page.get_text("words")) > 3:
            return False
        pix = page.get_pixmap(dpi=40, colorspace=pymupdf.csGRAY)
        dark = sum(1 for b in pix.samples if b < 110)
        return dark / max(1, len(pix.samples)) < 0.002

    # ---------- reference words + geometry ----------
    def _words(self, i: int):
        """[(x0, y0, x1, y1, word)], page width, page height, source name."""
        page = self.doc[i]
        words = [(w[0], w[1], w[2], w[3], w[4]) for w in page.get_text("words")]
        if len(words) >= 15:
            return words, page.rect.width, page.rect.height, "pdf"
        if not self.tesseract:
            return (words, page.rect.width, page.rect.height, "pdf") if words else ([], 0, 0, None)
        dpi = 300
        tsv = self.work / "ocr" / f"p{i + 1:04d}.tsv"
        if not tsv.exists():
            png = self.render(i, dpi)
            cmd = [self.tesseract, "stdin", "stdout", "-l", "eng", "--psm", "3", "-c", "tessedit_create_tsv=1"]
            if (TESSDATA / "eng.traineddata").exists():
                cmd[1:1] = ["--tessdata-dir", str(TESSDATA)]
            out = subprocess.run(cmd, input=png, capture_output=True, timeout=300).stdout
            tsv.write_bytes(out)
        words = []
        rows = csv.DictReader(io.StringIO(tsv.read_text("utf-8", "replace")), delimiter="\t",
                              quoting=csv.QUOTE_NONE)
        for r in rows:
            if r.get("level") == "5" and (r.get("text") or "").strip():
                x, y, w, h = (int(r[k]) for k in ("left", "top", "width", "height"))
                words.append((x, y, x + w, y + h, r["text"]))
        pix_w = self.doc[i].rect.width * dpi / 72
        pix_h = self.doc[i].rect.height * dpi / 72
        return words, pix_w, pix_h, "tesseract"

    def ref(self, i: int) -> dict:
        """Body lines of the page (running header / page number removed) + first-line indent."""
        if i in self._ref_cache:
            return self._ref_cache[i]
        words, W, H, source = self._words(i)
        res = {"source": source, "text": "", "indent": None, "lines": 0, "header": None}
        if not words:
            self._ref_cache[i] = res
            return res
        hs = [w[3] - w[1] for w in words]
        tol = 0.45 * statistics.median(hs)
        lines = []
        for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
            yc = (w[1] + w[3]) / 2
            if lines and abs(lines[-1]["yc"] - yc) <= tol:
                L = lines[-1]
                L["w"].append(w)
                L["yc"] = (L["yc"] * (len(L["w"]) - 1) + yc) / len(L["w"])
            else:
                lines.append({"yc": yc, "w": [w]})
        out = []
        for L in lines:
            ws = sorted(L["w"], key=lambda w: w[0])
            out.append({"x0": ws[0][0], "y0": min(w[1] for w in ws), "text": " ".join(w[4] for w in ws),
                        "n": len(ws)})
        # strip running header (contains a page number, near the top) and lone page numbers
        if out and out[0]["y0"] < 0.16 * H and out[0]["n"] <= 14 and \
                any(is_page_number(t) for t in out[0]["text"].split()):
            res["header"] = out.pop(0)["text"]
        while out and all(is_page_number(t) for t in out[-1]["text"].split()) and out[-1]["n"] <= 2:
            out.pop()
        while out and all(is_page_number(t) for t in out[0]["text"].split()) and out[0]["n"] <= 2:
            out.pop(0)
        if out:
            full = [L["x0"] for L in out if L["n"] >= 4] or [L["x0"] for L in out]
            margin = sorted(full)[len(full) // 5]
            first = out[0]
            if first["n"] >= 2:
                res["indent"] = (first["x0"] - margin) > 0.018 * W
        res["text"] = "\n".join(L["text"] for L in out)
        res["lines"] = len(out)
        self._ref_cache[i] = res
        return res


# ---------- running heads in model output ----------
_NUM = re.compile(r"\d{1,4}|[ivxlc]{1,6}", re.I)


def strip_running_head(md: str, ref: dict) -> str:
    """Drop a running header / page number the model copied despite instructions."""
    lines = md.splitlines()
    idx = [n for n, l in enumerate(lines) if l.strip()]
    if not idx:
        return md
    drop = set()
    for n in (idx[0], idx[-1]):
        if _NUM.fullmatch(lines[n].strip().strip("#*[] ")):
            drop.add(n)
    first = idx[0] if idx[0] not in drop else (idx[1] if len(idx) > 1 else None)
    if first is not None:
        s = re.sub(r"^#+\s*", "", lines[first].strip()).strip("* ")
        toks = s.split()
        header = ref.get("header")
        if header and SequenceMatcher(None, " ".join(norm_tokens(s)), " ".join(norm_tokens(header))).ratio() >= 0.8:
            drop.add(first)
        elif ref.get("source") is None and 2 <= len(toks) <= 14 and (
                _NUM.fullmatch(toks[-1]) or re.fullmatch(r"\d{1,4}", toks[0])):
            drop.add(first)
    return chr(10).join(l for n, l in enumerate(lines) if n not in drop).strip()


# ---------- verification ----------
def compare(md: str, ref_text: str) -> dict:
    """Align the model's words with the reference OCR words."""
    a, b = norm_tokens(ref_text), norm_tokens(md)
    if not a:
        return {"ratio": None, "gaps": [], "minor": [], "suspect": False}
    sm = SequenceMatcher(None, a, b, autojunk=False)
    gaps, minor = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        ocr, ai = " ".join(a[i1:i2]), " ".join(b[j1:j2])
        big = max(i2 - i1, j2 - j1) >= 4
        if big and tag == "replace":
            ja, jb = "".join(a[i1:i2]), "".join(b[j1:j2])
            sim = SequenceMatcher(None, ja, jb).ratio()
            if ja == jb or sim >= 0.85 or (max(i2 - i1, j2 - j1) <= 5 and sim >= 0.7):
                big = False                     # only word spacing / letter noise in the old OCR
        if big and tag == "delete" and (i1 == 0 or i2 == len(a)) and i2 - i1 <= 8 and \
                (is_page_number(a[i1]) or is_page_number(a[i2 - 1])):
            continue                            # running header / footer the layout check missed
        if big:
            kind = {"delete": "missing in AI text", "insert": "only in AI text"}.get(tag, "differs")
            gaps.append({"kind": kind, "ocr": ocr, "ai": ai})
        else:
            minor.append([ocr, ai])
    ratio = round(sm.ratio(), 4)
    return {"ratio": ratio, "gaps": gaps, "minor": minor, "suspect": bool(gaps) or ratio < 0.9}


def _badness(c):
    if c.get("truncated") or c.get("runaway"):
        return (2, 0)
    v = c.get("verify") or {}
    return (1 if v.get("suspect") else 0, -(v.get("ratio") or 0))


def _save(dest: Path, rec: dict):
    dest.write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")
    dest.with_suffix(".md").write_text(rec["md"], "utf-8")


def transcribe(src: PdfSource, plan: dict, model: str, dpi: int, redo=False, verify=True, fallback=None,
               log=print):
    """plan: {page_index: kind}. Results cached in work/vlm/pNNNN.json (+ .md).

    Each page is read by `model`; if the reading still disagrees with the OCR text after a retry at
    higher resolution, it is read once more by `fallback` (a larger, slower model) and the best
    reading is kept. Cached pages are re-checked with the current verifier and escalated if needed.
    """
    vlm.check_model(model)
    if fallback:
        vlm.check_model(fallback)
    todo = []
    for i in sorted(plan):
        dest = src.work / "vlm" / f"p{i + 1:04d}.json"
        if redo or not dest.exists():
            todo.append((i, None))
            continue
        rec = json.loads(dest.read_text("utf-8"))
        if rec.get("blank") or rec.get("kind") != "text" or not verify:
            continue
        rec["verify"] = compare(rec["md"], src.ref(i)["text"])          # re-check with current rules
        tried = rec.setdefault("models_tried", [rec.get("model", model)])
        if _badness(rec)[0] and fallback and fallback not in tried:
            todo.append((i, rec))
        else:
            _save(dest, rec)
    if not todo:
        log("All pages already read (cached).")
        return
    log(f"Reading {len(todo)} page(s) with {model}" + (f" (difficult pages: {fallback})" if fallback else "")
        + " ...")
    for k, (i, cached) in enumerate(todo, 1):
        kind = plan[i]
        dest = src.work / "vlm" / f"p{i + 1:04d}.json"
        if cached is None and src.is_blank(i):
            rec = {"page": i + 1, "kind": kind, "md": "", "blank": True}
        else:
            ref = src.ref(i) if verify else {"text": "", "source": "off"}
            if cached is None:
                best, tried = None, []
                attempts = [(model, dpi, False), (model, max(dpi + 50, 200), True)]
                if fallback and kind == "text" and verify:
                    attempts.append((fallback, dpi, False))
            else:
                best, tried = cached, cached["models_tried"]
                attempts = [(fallback, dpi, False)]
            for m, d, retry in attempts:
                r = vlm.read_page(m, src.render(i, d), kind, retry=retry)
                r["md"] = strip_running_head(r["md"], ref)
                r.update(dpi=d, model=m)
                if m not in tried:
                    tried.append(m)
                r["verify"] = compare(r["md"], ref["text"]) if kind == "text" else None
                if best is None or _badness(r) < _badness(best):
                    best = r
                if _badness(r)[0] == 0:
                    break
            rec = {**best, "page": i + 1, "kind": kind, "ref_source": ref.get("source"), "models_tried": tried}
        _save(dest, rec)
        v = rec.get("verify") or {}
        flag = " BLANK" if rec.get("blank") else (" CHECK" if _badness(rec)[0] else "")
        ratio = f" agree={v['ratio']:.3f}" if v.get("ratio") is not None else ""
        used = f" [{rec['model']}]" if rec.get("model") and rec.get("model") != model else ""
        log(f"  [{k}/{len(todo)}] page {i + 1} ({kind}) {rec.get('seconds', 0)}s{ratio}{used}{flag}")


def load_page(work: Path, i: int):
    """Transcription for page index i: manual edit wins over model output."""
    edit = work / "edits" / f"p{i + 1:04d}.md"
    if edit.exists():
        return {"md": edit.read_text("utf-8"), "edited": True}
    f = work / "vlm" / f"p{i + 1:04d}.json"
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    return None
