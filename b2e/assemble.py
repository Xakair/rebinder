"""Turn per-page Markdown transcriptions into chapters of clean XHTML."""
import re
import uuid
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

from .common import (Book, NavPoint, Section, FN_TOKEN, ends_terminal, esc, md_inline,
                     norm_tokens, plain_text, typography)
from .pdfsrc import load_page

TOOL_DIR = Path(__file__).resolve().parent.parent


# ---------- corrections ("training" by example) ----------
def load_corrections(work: Path):
    rules = []
    for f in (TOOL_DIR / "corrections.txt", work / "corrections.txt"):
        if not f.exists():
            continue
        for line in f.read_text("utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=>" not in line:
                continue
            wrong, right = (x.strip() for x in line.split("=>", 1))
            if wrong:
                pat = (r"(?<!\w)" if wrong[0].isalnum() else "") + re.escape(wrong) + \
                      (r"(?!\w)" if wrong[-1].isalnum() else "")
                rules.append((re.compile(pat), right))
    return rules


def apply_corrections(text, rules):
    for pat, right in rules:
        text = pat.sub(lambda m: right, text)
    return text


# ---------- joining ----------
WORD_RE = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")


def build_vocab(texts):
    c = Counter()
    for t in texts:
        c.update(WORD_RE.findall(t.lower()))
    return c


def join_text(a: str, b: str, vocab) -> str:
    a, b = a.rstrip(), b.lstrip()
    m = re.search(r"([^\W\d_]+)-$", a)
    if m and not a.endswith("--"):
        n = re.match(r"([^\W\d_]+)", b)
        if n:
            w1, w2 = m[1].lower(), n[1].lower()
            if vocab.get(f"{w1}-{w2}", 0) > vocab.get(w1 + w2, 0):
                return a + b
            return a[:-1] + b
        return a + b
    if a.endswith(("—", "–")):
        return a + b
    return a + " " + b


def should_join(prev: dict, nxt: dict, indent) -> bool:
    if prev["t"] not in ("p", "quote") or nxt["t"] != prev["t"]:
        return False
    pt, nt = FN_TOKEN.sub("", prev["text"]).rstrip(), nxt["text"].lstrip()
    if re.search(r"[^\W\d_]-$", pt):
        return True
    first = re.sub(r"^[\W_]+", "", nt)[:1]
    if first.islower():
        return True
    if not ends_terminal(pt):
        return True
    if indent is False:
        return True
    return False


# ---------- parsing one page ----------
SYM_NOTE = re.compile(r"^(\*{1,3}|†|‡|§)\s*([^*\s].*)$")
DEF_LINE = re.compile(r"^\[\^[\w-]+\]:?\s")


def _is_sym_note(s):
    m = SYM_NOTE.match(s)
    return bool(m) and m[2].count("*") % 2 == 0


def _trailing_note_lines(lines):
    """Indexes of lines in the footnote zone at the bottom of the page."""
    groups, cur = [], []
    for n, l in enumerate(lines):
        if l.strip():
            cur.append(n)
        elif cur:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)

    def is_note(n):
        s = lines[n].strip()
        return bool(DEF_LINE.match(s)) or _is_sym_note(s)
    zone = set()
    for g in reversed(groups):
        if is_note(g[0]):
            zone.update(g)                 # a footnote, possibly wrapped over several lines
            continue
        for n in reversed(g):              # footnotes glued under the last paragraph
            if is_note(n):
                zone.add(n)
            else:
                break
        break
    return zone


_MASK_RE = [re.compile(r"\*\*(?!\s)(.+?)(?<!\s)\*\*"),
            re.compile(r"(?<![\w*\\])\*(?![\s*])(.+?)(?<![\s\\])\*(?![\w*])")]
MARKER = re.compile(r"(?<=[^\s*\x00])(\*{1,3}|†|‡)(?=[\s,.;:)”’\"\[]|$)")


def stray_markers(text):
    masked = text
    for rx in _MASK_RE:
        masked = rx.sub(lambda m: "\x00" * len(m[0]), masked)
    return list(MARKER.finditer(masked))


def link_markers(text, keys):
    """Replace printed footnote marks (* ** †) left in the text by [^key], consuming keys in order."""
    out, last = [], 0
    for m in stray_markers(text):
        if not keys:
            break
        out.append(text[last:m.start()] + f"[^{keys.pop(0)}]")
        last = m.end()
    return "".join(out) + text[last:]


def strip_note_mark(text):
    """'[^1]: *Out of print' -> 'Out of print': the model copied the printed footnote mark into the note.
    Kept when the asterisks are real formatting ('*Title*, Paris 1897')."""
    m = re.match(r"^(\*{1,3}|†|‡|§)\s*(?=\S)", text)
    if not m:
        return text
    rest = text[m.end():]
    stars, left = text.count("*"), rest.count("*")
    if m[1][0] != "*" or left == 0 or (stars % 2 == 1 and left % 2 == 0):
        return rest
    return text


def parse_md(md: str, kind: str, vocab):
    blocks, notes, cont = [], {}, None
    cur = note = None
    gap = False
    lines = md.splitlines()
    trailing = _trailing_note_lines(lines) if kind == "text" else set()
    sym_n = [0]
    for n_line, raw in enumerate(lines):
        s = raw.strip()
        if not s:
            cur = note = None
            gap = True
            continue
        m = re.match(r"^\[\^([\w-]+)\]:\s*(.*)$", s)
        if not m and n_line in trailing:
            # footnote written as "[^1] text" (no colon) or as "* text" with the printed symbol
            m = re.match(r"^\[\^([\w-]+)\]\s+(\S.*)$", s) or None
            if m is None:
                sm = SYM_NOTE.match(s)
                if sm:
                    sym_n[0] += 1
                    m = (None, f"sym{sym_n[0]}", sm[2])
        if m:
            cur = None
            if m[1] == "cont":
                cont = join_text(cont, m[2], vocab) if cont else m[2]
            else:
                notes[m[1]] = m[2]
            note = m[1]
            continue
        if note:
            if note == "cont":
                cont = join_text(cont, s, vocab)
            else:
                notes[note] = join_text(notes[note], s, vocab)
            continue
        h = re.match(r"^(#{1,6})\s+(.*)$", s)
        if h:
            blocks.append({"t": "h", "level": len(h[1]), "text": h[2].strip()})
            cur, gap = None, False
            continue
        if re.fullmatch(r"([-*_]\s*){3,}", s):
            cur = None
            continue
        if kind == "plain":
            blocks.append({"t": "line", "text": s, "gap": gap})
            gap = False
            continue
        if kind == "index":
            lead = len(raw) - len(raw.lstrip(" "))
            blocks.append({"t": "idx", "level": min(3, lead // 2), "text": s.lstrip("-•* ").strip()})
            continue
        q = re.match(r"^>\s?(.*)$", s)
        t = "quote" if q else "p"
        txt = q[1].strip() if q else re.sub(r"^[-•]\s+", "", s)
        if not txt:
            cur = None
            continue
        if cur is not None and cur["t"] == t:
            cur["text"] = join_text(cur["text"], txt, vocab)
        else:
            cur = {"t": t, "text": txt}
            blocks.append(cur)
        gap = False
    notes = {k: strip_note_mark(v) for k, v in notes.items()}
    return blocks, notes, cont


def gather(pages, kind, vocab, rules, counter):
    """pages: [(index, md, indent)] -> blocks incl. {'t': 'note'} blocks; counter: [next note id]."""
    out = []
    for i, md, indent in pages:
        md = apply_corrections(md, rules)
        blocks, notes, cont = parse_md(md, kind, vocab)
        if cont:
            prev_notes = [b for b in out if b["t"] == "note"]
            if prev_notes:
                prev_notes[-1]["text"] = join_text(prev_notes[-1]["text"], cont, vocab)
            else:
                blocks.insert(0, {"t": "p", "text": cont})
        # footnote text that leaked into the body as well (e.g. ": Cf. ..."): drop the duplicate
        if notes:
            nt = [plain_text(v).lower() for v in notes.values()]
            blocks = [b for b in blocks if not (b["t"] == "p" and len(plain_text(b["text"])) > 15 and any(
                _similar(plain_text(b["text"]).lstrip(": ").lower(), t) > 0.85 for t in nt))]
        # printed footnote marks (* ** *** †) left in the text
        textual = [b for b in blocks if b["t"] in ("p", "quote", "h", "line")]
        keys = list(notes)
        marks = sum(len(stray_markers(b["text"])) for b in textual)
        if keys and marks == len(keys):
            # the printed marks are where the notes really belong: trust them over the model's [^N]
            for b in blocks:
                b["text"] = re.sub(r"\[\^(" + "|".join(map(re.escape, keys)) + r")\]", "", b["text"])
            todo = keys[:]
            for b in textual:
                b["text"] = link_markers(b["text"], todo)
            blocks = [b for b in blocks if b["t"] != "p" or b["text"].strip()]
        else:
            used = set(re.findall(r"\[\^([\w-]+)\]", " ".join(b["text"] for b in blocks)))
            unclaimed = [k for k in keys if k not in used]
            for b in textual:
                if unclaimed:
                    b["text"] = link_markers(b["text"], unclaimed)
        # a page that starts with a "heading" in the middle of an unfinished sentence: it is text
        prev_body = [b for b in out if b["t"] not in ("note", "orphan")]
        if kind == "text" and prev_body and blocks and blocks[0]["t"] == "h" and prev_body[-1]["t"] == "p" \
                and not ends_terminal(prev_body[-1]["text"]) \
                and not re.match(r"^([IVXLC]+|\d+|[A-Z])\.\s", plain_text(blocks[0]["text"])):
            blocks[0] = {"t": "p", "text": blocks[0]["text"]}
        keymap = {}
        for key in notes:
            counter[0] += 1
            keymap[key] = counter[0]

        def ref(m):
            return f"\x01{keymap[m[1]]}\x02" if m[1] in keymap else ""
        for b in blocks:
            b["text"] = re.sub(r"\[\^([\w-]+)\]", ref, b["text"])
            b["page"] = i + 1
            if b["t"] == "p" and not FN_TOKEN.sub("", b["text"]).strip():
                b["t"] = "orphan"          # a footnote mark standing alone (usually on the title)
        body = [b for b in out if b["t"] not in ("note", "orphan")]
        orphans = [b for b in blocks if b["t"] == "orphan"]
        blocks = [b for b in blocks if b["t"] != "orphan"]
        if body and blocks and kind == "text" and should_join(body[-1], blocks[0], indent):
            body[-1]["text"] = join_text(body[-1]["text"], blocks[0]["text"], vocab)
            blocks = blocks[1:]
        if kind == "plain" and blocks and out:
            blocks[0]["gap"] = True
        out.extend(blocks)
        out.extend(orphans)
        for key, gid in keymap.items():
            out.append({"t": "note", "id": gid, "text": re.sub(r"\[\^[\w-]+\]", "", notes[key]),
                        "page": i + 1})
    return out


# ---------- titles ----------
def split_label(title: str):
    m = re.match(r"^\s*([IVXLC]+|\d+)\.\s+(.+)$", title)
    return (m[1], m[2].strip()) if m else ("", title.strip())


def _similar(a, b):
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def strip_title_blocks(blocks, title):
    """Remove the chapter title as printed on its first page; return a better-spelled title if found."""
    label, main = split_label(title)
    toks = set(norm_tokens(title))
    better, refs = None, ""
    n = 0
    while blocks and n < 4:
        b = blocks[0]
        if b["t"] not in ("h", "p", "line"):
            break
        txt = plain_text(b["text"])
        bt = norm_tokens(txt)
        if not bt or len(bt) > 15:
            break
        _, txt_main = split_label(txt)
        sim = _similar(txt_main, main)
        head = txt_main[:len(main)]
        if b["t"] == "h" and len(txt_main) > 1.3 * len(main) and _similar(head, main) >= 0.85 \
                and txt_main[len(main):][:1] in (" ", ""):
            # title and subtitle in one heading ('Salute to Von Mises For 92 Years ...'): keep the subtitle
            refs += "".join(m[0] for m in FN_TOKEN.finditer(b["text"]))
            if head != head.upper() and not better:
                better = head
            blocks[0] = {"t": "p", "text": txt_main[len(main):].strip(), "page": b.get("page", 0)}
            break
        if set(bt) <= toks or sim >= 0.75:
            if sim >= 0.75 and txt_main != txt_main.upper() and len(txt_main) >= 0.6 * len(main):
                better = txt_main
            refs += "".join(m[0] for m in FN_TOKEN.finditer(b["text"]))   # footnote mark on the title
            blocks.pop(0)
            n += 1
        else:
            break
    if refs:
        blocks.insert(0, {"t": "orphan", "text": refs, "page": min((b["page"] for b in blocks), default=0)})
    return better


def relocate_chapter_starts(units, vocab):
    """A chapter that begins mid-page: text above its title belongs to the previous chapter."""
    for k in range(1, len(units)):
        cur, prev = units[k], units[k - 1]
        if cur["kind"] != "text" or prev["kind"] != "text" or not cur["blocks"]:
            continue
        label, main = split_label(cur["display"] or cur["title"])
        first_page = cur["blocks"][0]["page"]
        idx = None
        for j, b in enumerate(cur["blocks"]):
            if b["page"] != first_page:
                break
            if b["t"] in ("h", "p") and len(norm_tokens(plain_text(b["text"]))) <= 20 and \
                    _similar(split_label(plain_text(b["text"]))[1], main) >= 0.7:
                idx = j
                break
        if not idx:
            continue
        lab = plain_text(cur["blocks"][idx - 1]["text"])
        if cur["blocks"][idx - 1]["t"] in ("h", "p") and (lab == label or re.fullmatch(r"[IVXLC]+\.?|\d+\.?", lab)):
            idx -= 1
        moved = [b for b in cur["blocks"][:idx] if b["t"] not in ("note", "orphan")]
        if not moved:
            continue
        cur["blocks"] = [b for b in cur["blocks"][idx:]] + [b for b in cur["blocks"][:idx] if b["t"] == "orphan"]
        ids = {int(m[1]) for b in moved for m in FN_TOKEN.finditer(b["text"])}
        notes = [b for b in cur["blocks"] if b["t"] == "note" and b["id"] in ids]
        cur["blocks"] = [b for b in cur["blocks"] if b not in notes]
        body = [b for b in prev["blocks"] if b["t"] not in ("note", "orphan")]
        if body and should_join(body[-1], moved[0], None):
            body[-1]["text"] = join_text(body[-1]["text"], moved[0]["text"], vocab)
            moved = moved[1:]
        prev["blocks"].extend(moved + notes)


# ---------- rendering ----------
def render(blocks, title, label, kind, show_title=True):
    out, subheads = [], []
    notes = [b for b in blocks if b["t"] == "note"]
    first_page = min((b["page"] for b in blocks), default=0)
    # footnote marks standing alone: on the first page they belong to the title, else to the paragraph before
    title_refs = ""
    for n, b in enumerate(blocks):
        if b["t"] != "orphan":
            continue
        prev = next((p for p in reversed(blocks[:n]) if p["t"] in ("p", "quote", "line", "h")), None)
        if b["page"] == first_page or prev is None:
            title_refs += b["text"]
        else:
            prev["text"] += b["text"]
    local = {b["id"]: n for n, b in enumerate(notes, 1)}
    referenced = set()

    def inline(text):
        def sub(m):
            gid = int(m[1])
            if gid not in local:
                return ""
            if gid in referenced:
                return f"\x05{local[gid]}\x06"         # second reference to the same note: link, no id
            referenced.add(gid)
            return f"\x01{local[gid]}\x02"
        return md_inline(FN_TOKEN.sub(sub, text))

    if show_title:
        if label:
            out.append(f"  <h2>{esc(label)}</h2>")
        out.append(f'  <h1 id="ch">{esc(title)}{inline(title_refs)}</h1>')
    elif title_refs:
        first = next((b for b in blocks if b["t"] not in ("note", "orphan")), None)
        if first:
            first["text"] = title_refs + first["text"]

    prev, in_quote, last_letter, k = "h", False, None, 0
    for b in blocks:
        t = b["t"]
        if t in ("note", "orphan"):
            continue
        if t != "quote" and in_quote:
            out.append("  </blockquote>")
            in_quote = False
        if t == "quote":
            if not in_quote:
                out.append("  <blockquote>")
                in_quote = True
            out.append(f"    <p>{inline(b['text'])}</p>")
        elif t == "h":
            k += 1
            out.append(f'  <h3 id="s{k}">{inline(b["text"])}</h3>')
            subheads.append((f"s{k}", plain_text(b["text"])))
        elif t == "p":
            cls = ' class="noindent"' if prev in ("h", "quote") else ""
            out.append(f"  <p{cls}>{inline(b['text'])}</p>")
        elif t == "line":
            cls = "noindent margintop" if b.get("gap") and prev != "h" else "noindent"
            out.append(f'  <p class="{cls}">{inline(b["text"])}</p>')
        elif t == "idx":
            lvl = b["level"]
            cls = ["index", "indextwo", "indexthree", "indexfour"][lvl]
            if lvl == 0:
                letter = re.sub(r"^[\W\d_]+", "", plain_text(b["text"]))[:1].upper()
                if last_letter and letter and letter != last_letter:
                    cls += " margintop"
                last_letter = letter or last_letter
            out.append(f'  <p class="{cls}">{inline(b["text"])}</p>')
        prev = t
    if in_quote:
        out.append("  </blockquote>")
    if notes:
        out.append("  <hr />")
        for b in notes:
            n = local[b["id"]]
            text = md_inline(b["text"])
            if b["id"] in referenced:
                out.append(f'  <p><a href="#ft{n}" id="fn{n}">[{n}]</a> {text}</p>')
            else:
                out.append(f'  <p id="fn{n}">{text}</p>')
    return "\n\n".join(out), subheads


# ---------- whole book ----------
def build_book(src, cfg, work: Path, plan: dict, log=print):
    rules = load_corrections(work)
    pages_md, indents, uses, missing = {}, {}, {}, []
    for i in sorted(plan):
        rec = load_page(work, i, plan[i])
        if rec is None:
            missing.append(i + 1)
            continue
        pages_md[i], indents[i], uses[i] = rec["md"], rec.get("indent"), rec.get("uses_indent")
    vocab = build_vocab(pages_md.values())

    def page_list(idxs):
        idxs = [i for i in idxs if i in pages_md]
        styled = any(uses[i] for i in idxs)       # a chapter set without indents: indent tells nothing
        return [(i, pages_md[i], indents[i] if styled else None) for i in idxs]

    chapters = cfg["chapters"]
    units = []          # (title, kind, in_toc, blocks, display_title)
    counter = [0]
    if chapters == "auto":
        blocks = gather(page_list(sorted(plan)), "text", vocab, rules, counter)
        cur = {"title": "Front Matter", "blocks": []}
        units_raw = [cur]
        for b in blocks:
            if b["t"] == "h" and b["level"] == 1:
                cur = {"title": plain_text(b["text"]), "blocks": []}
                units_raw.append(cur)
                continue
            cur["blocks"].append(b)
        for u in units_raw:
            if u["blocks"] or u["title"] != "Front Matter":
                units.append({"title": u["title"], "kind": "text", "toc": True, "blocks": u["blocks"],
                              "display": None})
    else:
        for n, ch in enumerate(chapters):
            kind = ch.get("kind", "text")
            if kind == "skip":
                continue
            end = chapters[n + 1]["start"] - 1 if n + 1 < len(chapters) else src.n
            idxs = [i for i in range(ch["start"] - 1, end) if i in plan]
            if not idxs:
                continue
            blocks = gather(page_list(idxs), kind, vocab, rules, counter)
            units.append({"title": ch["title"], "kind": kind, "toc": ch.get("toc", True), "blocks": blocks,
                          "display": ch.get("display_title")})
        relocate_chapter_starts(units, vocab)

    book = Book(title=cfg["title"], author=cfg["author"], subtitle=cfg.get("subtitle", ""),
                language=cfg.get("language", "en"), identifier=cfg.setdefault("uuid", str(uuid.uuid4())),
                titlepage_extra=cfg.get("titlepage_extra", []))
    titles = []
    for n, u in enumerate(units, 1):
        title, kind, in_toc, blocks, display = u["title"], u["kind"], u["toc"], u["blocks"], u["display"]
        fn = f"{n:02d}.xhtml"
        label, main = split_label(display or title)
        better = strip_title_blocks(blocks, display or title)
        if better and not display and better.lower() != main.lower():
            main = better
        main = typography(main)
        full = f"{label}. {main}" if label else main
        titles.append((title, full))
        body, subheads = render(blocks, main, label, kind, show_title=in_toc or kind != "plain")
        book.sections.append(Section(fn, full, body, in_toc))
        if in_toc:
            book.nav.append(NavPoint(full, f"Text/{fn}",
                                     [NavPoint(t, f"Text/{fn}#{sid}") for sid, t in subheads]))
    first_text = next((k for k, u in enumerate(units) if u["kind"] == "text"), 0)
    book.toc_index = first_text

    cover_img = cfg.get("cover_image")
    if cover_img and Path(cover_img).exists():
        p = Path(cover_img)
        book.cover = (p.read_bytes(), "png" if p.suffix.lower() == ".png" else "jpg")
    elif cfg.get("cover_page"):
        book.cover = (src.render_jpeg(cfg["cover_page"] - 1), "jpg")
    return book, {"missing": missing, "titles": titles}
