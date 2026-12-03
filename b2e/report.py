"""HTML review report: pages where GLM's full-page and per-box readings disagree."""
from pathlib import Path

from . import glm
from .common import esc, attr
from .pdfsrc import load_rec

CSS = """
:root{--bg:#fbfaf7;--fg:#1d1c1a;--muted:#6b6862;--line:#e3dfd6;--card:#fff;--warn:#b4530a;--ok:#2f7d4f;--mark:#fde68a}
@media (prefers-color-scheme:dark){:root{--bg:#171614;--fg:#ece9e2;--muted:#9a968d;--line:#34312c;--card:#211f1c;--warn:#f59e0b;--ok:#4ade80;--mark:#6b5310}}
body{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0 auto;max-width:1100px;padding:24px 16px}
h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:28px 0 8px}
.muted{color:var(--muted)} .warn{color:var(--warn)} .ok{color:var(--ok)}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px;margin:12px 0;display:grid;grid-template-columns:220px 1fr;gap:16px}
.card img{width:100%;border:1px solid var(--line)}
table{border-collapse:collapse;width:100%;font-size:14px} td,th{border-bottom:1px solid var(--line);padding:4px 6px;text-align:left;vertical-align:top}
code{background:var(--line);padding:1px 4px;border-radius:3px}
mark{background:var(--mark);color:inherit}
details{margin-top:6px} summary{cursor:pointer;color:var(--muted)}
@media (max-width:640px){.card{grid-template-columns:1fr}}
"""


def _w(word, used):
    s = esc(word) or "∅"
    return f"<b>{s}</b>" if used else s


def _flag(ratio, diffs, rec):
    why = []
    if rec.get("full_cut"):
        why.append("full-page reading was cut off")
    big = [d for d in diffs if max(len(d[0].split()), len(d[1].split())) >= 3]
    if big:
        why.append(f"{len(big)} passage(s) read differently")
    if ratio is not None and ratio < 0.97:
        why.append(f"agreement {ratio * 100:.1f}%")
    return why


def write_report(work: Path, src, plan: dict, info: dict, out_epub: Path, epubcheck: str):
    edited = {int(p.stem[1:]) for p in (work / "edits").glob("p*.md")}
    rows, flagged, blank, ratios, small = [], [], [], [], 0
    for i in sorted(plan):
        rec = load_rec(work, i)
        if rec is None:
            continue
        if rec.get("blank"):
            blank.append(i + 1)
            continue
        ratio, diffs = glm.disagreements(rec)
        if ratio is not None:
            ratios.append(ratio)
        why = _flag(ratio, diffs, rec)
        if why and i + 1 not in edited:
            flagged.append((i, rec, why, diffs))
        elif diffs:
            small += len(diffs)
            rows.append((i, diffs))

    h = [f"<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>Conversion Review</title><style>{CSS}</style>",
         f"<h1>Conversion review</h1><p class='muted'>{esc(out_epub.name)}</p>",
         "<p class='muted'>Every page is read twice by GLM-OCR: once as a whole page (the text used in the "
         "book) and once box by box after layout detection (used to find headings, footnotes and running "
         "heads). Where the two readings differ, one of them misread the scan.</p>",
         "<table>",
         f"<tr><td>Pages read</td><td>{len(plan) - len(info['missing'])}</td></tr>",
         f"<tr><td>Blank pages</td><td>{', '.join(map(str, blank)) or 'none'}</td></tr>",
         f"<tr><td>Average agreement of the two readings</td><td>{sum(ratios) / len(ratios) * 100:.2f}%</td></tr>"
         if ratios else "",
         f"<tr><td>Pages to check</td><td class='{'warn' if flagged else 'ok'}'>{len(flagged)}</td></tr>",
         f"<tr><td>Single-word differences on other pages</td><td>{small}</td></tr>",
         f"<tr><td>Pages edited by hand</td><td>{len(edited)}</td></tr>",
         f"<tr><td>Pages not read</td><td class='{'warn' if info['missing'] else ''}'>"
         f"{', '.join(map(str, info['missing'])) or 'none'}</td></tr>",
         (f"<tr><td>epubcheck</td><td>{esc(epubcheck)}</td></tr>" if epubcheck else "") + "</table>",
         "<h2>How to fix a page</h2><p>Copy <code>glm/pNNNN.md</code> to <code>edits/pNNNN.md</code> in the work "
         "folder, correct it, and run the same command again (add <code>--no-ocr</code> to skip reading). "
         "Words that are wrong everywhere can go in <code>corrections.txt</code> as <code>wrong =&gt; right</code>. "
         "Read a page again with <code>--redo-pages N</code>.</p>"]

    h.append("<h2>Chapter titles</h2><table><tr><th>From PDF bookmarks</th><th>Used in the e-book</th></tr>")
    for a, b in info["titles"]:
        h.append(f"<tr><td>{esc(a)}</td><td>{'<mark>' if a != b else ''}{esc(b)}{'</mark>' if a != b else ''}</td></tr>")
    h.append("</table>")

    h.append(f"<h2>Pages to check ({len(flagged)})</h2>")
    if not flagged:
        h.append("<p class='ok'>None: the two readings agree everywhere except single words.</p>")
    for i, rec, why, diffs in flagged:
        img = src.render(i).relative_to(work).as_posix()
        t = "".join(f"<tr><td>{_w(a, u == 'full')}</td><td>{_w(b, u == 'box')}</td></tr>" for a, b, u in diffs)
        h.append(f"<div class='card'><a href='{attr(img)}'><img src='{attr(img)}' alt='page {i + 1}'></a><div>"
                 f"<b>Page {i + 1}</b> <span class='warn'>{esc(', '.join(why))}</span>"
                 f"<table><tr><th>Full-page reading</th><th>Box reading</th></tr>{t}</table>"
                 f"<details><summary>Page text</summary><pre style='white-space:pre-wrap'>"
                 f"{esc(glm.page_markdown(rec, plan[i]))}</pre></details></div></div>")

    h.append("<h2>Single-word differences</h2><p class='muted'>The <b>bold</b> word is in the book. Where the "
             "letters differ the box reading wins (the full-page reading tends to correct the printer's "
             "spelling); where only accents differ the full-page reading wins.</p>"
             "<table><tr><th>Page</th><th>Full-page / box reading</th></tr>")
    for i, diffs in rows:
        img = src.render(i).relative_to(work).as_posix()
        items = "; ".join(f"{_w(a, u == 'full')} / {_w(b, u == 'box')}" for a, b, u in diffs)
        h.append(f"<tr><td><a href='{attr(img)}'>{i + 1}</a></td><td>{items}</td></tr>")
    h.append("</table>")
    out = work / "report.html"
    out.write_text("\n".join(x for x in h if x), "utf-8")
    return out, len(flagged)
