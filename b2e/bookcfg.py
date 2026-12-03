"""Per-book settings (book.json in the work folder). Created automatically, editable by hand."""
import json
import re
from pathlib import Path

HELP = {
    "_help": [
        "Edit this file and run rebinder again; cached page readings are reused.",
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


def load_or_create(work: Path, src, overrides: dict) -> dict:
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
            "titlepage_read": False,
        })
        if cfg["chapters"] == "auto":
            cfg["skip_pages"] = [cfg["cover_page"]]   # the title page becomes the cover
    cfg["_overrides"] = {k: v for k, v in overrides.items() if v is not None}
    cfg.update(cfg["_overrides"])
    return cfg


def save(work: Path, cfg: dict):
    data = {k: v for k, v in cfg.items() if k != "_overrides"}
    (work / "book.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def parse_titlepage(text: str) -> dict:
    """Title, subtitle, author and edition from the reading of the title page.
    'Title / subtitle lines / by / Author / Edition / Publisher' is the usual order."""
    paras = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text) if p.strip()]
    tp = {"title": "", "subtitle": "", "author": "", "titlepage_extra": []}
    if not paras:
        return tp
    tp["title"] = paras[0]
    rest = paras[1:]
    by = next((n for n, p in enumerate(rest) if re.match(r"^by\b", p, re.I) or re.search(r"\bby$", p, re.I)), None)
    if by is not None:
        head = re.sub(r"\s*\bby$", "", rest[by], flags=re.I)
        own = re.sub(r"^by\s*", "", head, flags=re.I) if re.match(r"^by\b", head, re.I) else ""
        tp["subtitle"] = " ".join(rest[:by] + ([head] if head and not own else []))
        after = rest[by + 1:]
        tp["author"] = own or (after.pop(0) if after else "")
        for p in after:
            if re.search(r"\b(edition|printing|volume|vol\.|revised|translated|edited)\b", p, re.I):
                tp["titlepage_extra"].append(p)
    return tp


def fill_from_titlepage(work: Path, cfg: dict, src, rec, log=print):
    """First run only: take title/author from the GLM reading of the cover page where the PDF has none."""
    if cfg.get("titlepage_read", True):
        return
    tp = parse_titlepage(rec.get("full", "")) if rec and not rec.get("blank") else {}
    fixed = cfg["_overrides"]
    for k in ("title", "subtitle", "author", "titlepage_extra"):
        if k not in fixed and tp.get(k) and not cfg.get(k):
            cfg[k] = tp[k]
    cfg["title"] = cfg["title"] or src.path.stem
    cfg["author"] = cfg["author"] or "Unknown"
    cfg["titlepage_read"] = True
    save(work, cfg)
    log(f"Title page: {cfg['title']!r} / {cfg['subtitle']!r} / by {cfg['author']!r}"
        f" (fix in book.json or with --title/--subtitle/--author)")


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
