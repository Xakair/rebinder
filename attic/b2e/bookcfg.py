"""Per-book settings (book.json in the work folder). Created automatically, editable by hand."""
import json
import re
from pathlib import Path

from . import vlm

HELP = {
    "_help": [
        "Edit this file and run book2epub again; cached page readings are reused.",
        "chapters: 'start' is the 1-based PDF page where the chapter begins; it ends where the next one starts.",
        "kind: text (normal prose) | plain (keep lines, e.g. copyright page) | index (one entry per line)"
        " | skip (leave out, e.g. the printed contents page or the original title page).",
        "toc: false keeps a chapter out of the table of contents.",
        "If chapters is \"auto\", chapters are split at headings the model marks with '#'.",
        "skip_pages: extra 1-based pages to leave out (blank pages, ads, plates).",
    ]
}


def _kind_for(title: str) -> str:
    low = title.lower().strip()
    if re.search(r"\b(title|tite|titel)\s*-?\s*page\b", low) or low in ("title", "cover", "front cover"):
        return "titlepage"
    if re.fullmatch(r"(table of )?contents?", low):
        return "skip"
    if low.startswith("index"):
        return "index"
    return "text"


def chapters_from_outline(toc, npages):
    entries = [(t.strip(), p) for lvl, t, p in toc if lvl == 1 and 1 <= p <= npages]
    entries.sort(key=lambda e: e[1])
    chapters = []
    for n, (title, page) in enumerate(entries):
        kind = _kind_for(title)
        nxt = entries[n + 1][1] if n + 1 < len(entries) else npages + 1
        if kind == "titlepage":
            chapters.append({"title": "Title Page", "start": page, "kind": "skip"})
            if nxt - page > 1:
                chapters.append({"title": "Copyright", "start": page + 1, "kind": "plain", "toc": False})
            continue
        chapters.append({"title": title, "start": page, "kind": kind})
    if chapters and chapters[0]["start"] > 1:
        chapters.insert(0, {"title": "Front Matter", "start": 1, "kind": "skip"})
    return chapters


def load_or_create(work: Path, src, model: str, overrides: dict, log=print) -> dict:
    f = work / "book.json"
    if f.exists():
        cfg = json.loads(f.read_text("utf-8"))
    else:
        meta = src.doc.metadata or {}
        cfg = dict(HELP)
        cfg.update({
            "title": (meta.get("title") or "").strip(),
            "subtitle": "",
            "author": (meta.get("author") or "").strip(),
            "titlepage_extra": [],
            "language": "en",
            "cover_page": 1,
            "skip_pages": [],
            "chapters": chapters_from_outline(src.doc.get_toc(), src.n) or "auto",
        })
        try:
            log("Reading the title page ...")
            vlm.check_model(model)
            tp = vlm.read_titlepage(model, src.render(cfg["cover_page"] - 1, 150))
            cfg["title"] = cfg["title"] or tp["title"]
            cfg["author"] = cfg["author"] or tp["author"]
            cfg["subtitle"] = tp["subtitle"]
            cfg["titlepage_extra"] = [x for x in (tp["edition"],) if x]
        except vlm.VLMError as e:
            log(f"  (could not read title page: {e})")
        if cfg["chapters"] == "auto":
            cfg["skip_pages"] = [cfg["cover_page"]]   # the title page becomes the cover
        cfg["title"] = cfg["title"] or src.path.stem
        cfg["author"] = cfg["author"] or "Unknown"
    for k, v in overrides.items():
        if v is not None:
            cfg[k] = v
    f.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    return cfg


def page_plan(cfg: dict, npages: int, only=None) -> dict:
    """{page_index: kind} for every page that must be read."""
    skip = {p - 1 for p in cfg.get("skip_pages", [])}
    plan = {}
    chapters = cfg["chapters"]
    if chapters == "auto":
        ranges = [(0, npages, "text")]
    else:
        ranges = []
        for n, ch in enumerate(chapters):
            end = chapters[n + 1]["start"] - 1 if n + 1 < len(chapters) else npages
            ranges.append((ch["start"] - 1, end, ch.get("kind", "text")))
    for a, b, kind in ranges:
        if kind == "skip":
            continue
        for i in range(a, b):
            if i not in skip and (only is None or i in only):
                plan[i] = kind
    return plan
