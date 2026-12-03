"""HTML review report: pages where the AI reading and the OCR text disagree."""
import json
from pathlib import Path

from .common import esc, attr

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


def write_report(work: Path, plan: dict, info: dict, out_epub: Path, epubcheck: str):
    recs = []
    for i in sorted(plan):
        f = work / "vlm" / f"p{i + 1:04d}.json"
        if f.exists():
            recs.append(json.loads(f.read_text("utf-8")))
    edited = {int(p.stem[1:]) for p in (work / "edits").glob("p*.md")}
    ratios = [r["verify"]["ratio"] for r in recs if r.get("verify") and r["verify"].get("ratio") is not None]
    flagged = [r for r in recs if r["page"] not in edited and (
        r.get("truncated") or r.get("runaway") or (r.get("verify") or {}).get("suspect"))]
    minor_total = sum(len((r.get("verify") or {}).get("minor", [])) for r in recs)

    h = [f"<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>Conversion Review</title><style>{CSS}</style>",
         f"<h1>Conversion review</h1><p class='muted'>{esc(out_epub.name)}</p>",
         "<table>",
         f"<tr><td>Pages read by the AI</td><td>{len(recs)}</td></tr>",
         f"<tr><td>Average agreement with the scan's OCR text</td><td>"
         f"{(sum(ratios) / len(ratios) * 100):.1f}%</td></tr>" if ratios else "",
         f"<tr><td>Pages to check</td><td class='{'warn' if flagged else 'ok'}'>{len(flagged)}</td></tr>",
         f"<tr><td>Small word differences (mostly OCR errors the AI fixed)</td><td>{minor_total}</td></tr>",
         f"<tr><td>Pages edited by hand</td><td>{len(edited)}</td></tr>",
         f"<tr><td>Pages with no AI reading (OCR text used)</td><td class='{'warn' if info['missing'] else ''}'>"
         f"{len(info['missing'])}</td></tr>",
         f"<tr><td>epubcheck</td><td>{esc(epubcheck)}</td></tr></table>",
         "<h2>How to fix a page</h2><p>Copy <code>vlm/pNNNN.md</code> to <code>edits/pNNNN.md</code> in the work "
         "folder, correct it, and run the same command again. Words that are wrong everywhere can go in "
         "<code>corrections.txt</code> as <code>wrong =&gt; right</code>. Re-read a page with the AI with "
         "<code>--redo-pages N</code>.</p>"]

    h.append("<h2>Chapter titles</h2><table><tr><th>From PDF bookmarks</th><th>Used in the e-book</th></tr>")
    for a, b in info["titles"]:
        h.append(f"<tr><td>{esc(a)}</td><td>{'<mark>' if a != b else ''}{esc(b)}{'</mark>' if a != b else ''}</td></tr>")
    h.append("</table>")

    h.append(f"<h2>Pages to check ({len(flagged)})</h2>")
    if not flagged:
        h.append("<p class='ok'>None: the AI reading matched the OCR text everywhere except for single-word fixes.</p>")
    for r in flagged:
        p = r["page"]
        img = f"img/p{p:04d}_{r.get('dpi', 150)}.png"
        why = []
        if r.get("truncated"):
            why.append("output was cut off")
        if r.get("runaway"):
            why.append("output repeats itself")
        v = r.get("verify") or {}
        if v.get("ratio") is not None:
            why.append(f"agreement {v['ratio'] * 100:.1f}%")
        rows = "".join(f"<tr><td>{esc(g['kind'])}</td><td>{esc(g['ocr'])}</td><td>{esc(g['ai'])}</td></tr>"
                       for g in v.get("gaps", []))
        h.append(f"<div class='card'><a href='{attr(img)}'><img src='{attr(img)}' alt='page {p}'></a><div>"
                 f"<b>Page {p}</b> <span class='warn'>{esc(', '.join(why))}</span>"
                 f"<table><tr><th></th><th>OCR text</th><th>AI text</th></tr>{rows}</table>"
                 f"<details><summary>AI text</summary><pre style='white-space:pre-wrap'>{esc(r.get('md', ''))}</pre>"
                 f"</details></div></div>")

    h.append("<h2>Single-word differences</h2><p class='muted'>Usually the scan's OCR was wrong and the AI is right. "
             "Skim for places where the AI may have changed an unusual spelling.</p><table>"
             "<tr><th>Page</th><th>OCR text → AI text</th></tr>")
    for r in recs:
        minor = (r.get("verify") or {}).get("minor", [])
        if minor:
            items = "; ".join(f"{esc(a) or '∅'} → <b>{esc(b) or '∅'}</b>" for a, b in minor)
            h.append(f"<tr><td><a href='img/p{r['page']:04d}_{r.get('dpi', 150)}.png'>{r['page']}</a></td>"
                     f"<td>{items}</td></tr>")
    h.append("</table>")
    out = work / "report.html"
    out.write_text("\n".join(x for x in h if x), "utf-8")
    return out, len(flagged)
