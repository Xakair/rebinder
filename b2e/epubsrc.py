"""EPUB input: keep the content, drop the old styling, rebuild on the reference template."""
import html as htmllib
import posixpath
import re
import uuid
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urldefrag

from .common import Book, NavPoint, Section, TERMINAL, attr, esc

NS = {"opf": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/",
      "ncx": "http://www.daisy.org/z3986/2005/ncx/", "c": "urn:oasis:names:tc:opendocument:xmlns:container"}
VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "wbr", "source", "image"}
SKIP = {"script", "style", "head", "title", "noscript", "button", "input", "select", "textarea", "form", "audio",
        "video", "iframe", "object", "embed", "map", "math"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
CONTAINERS = {"div", "section", "article", "body", "header", "footer", "aside", "main", "figure", "figcaption",
              "center", "nav", "dl", "dd", "dt", "hgroup", "html", "li", "td", "th", "tbody", "thead", "tr",
              "address", "details", "summary"}
BLOCKLIKE = CONTAINERS | HEADINGS | {"p", "blockquote", "ul", "ol", "table", "hr", "pre"}


# ---------- tiny DOM ----------
class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.children, self.parent = tag, attrs, [], parent

    def iter(self):
        yield self
        for c in self.children:
            if isinstance(c, Node):
                yield from c.iter()

    def text(self):
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root

    @staticmethod
    def _name(tag):
        return tag.lower().split(":")[-1]

    def handle_starttag(self, tag, attrs):
        tag = self._name(tag)
        n = Node(tag, {k.lower().split(":")[-1]: (v or "") for k, v in attrs}, self.cur)
        self.cur.children.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self._name(tag) not in VOID:
            self.cur = self.cur.parent

    def handle_endtag(self, tag):
        tag = self._name(tag)
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def parse_html(text: str) -> Node:
    b = _Builder()
    b.feed(text)
    b.close()
    return b.root


# ---------- CSS: which classes mean italic / bold / centered ----------
def style_flags(decl: str) -> set:
    d, f = decl.lower(), set()
    if re.search(r"font-style\s*:\s*(italic|oblique)", d):
        f.add("i")
    if re.search(r"font-weight\s*:\s*(bold|bolder|[6-9]00)", d):
        f.add("b")
    if re.search(r"text-align\s*:\s*center", d):
        f.add("center")
    if re.search(r"text-align\s*:\s*right", d):
        f.add("right")
    if re.search(r"display\s*:\s*none", d):
        f.add("hidden")
    return f


def css_classes(css: str) -> dict:
    out = {}
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        flags = style_flags(body)
        if not flags:
            continue
        for s in sel.split(","):
            m = re.fullmatch(r"\s*[\w-]*\.([\w-]+)\s*", s)
            if m:
                out.setdefault(m[1], set()).update(flags)
    return out


def fix_id(s):
    if not s:
        return ""
    s = re.sub(r"[^\w.-]", "_", s)
    return s if re.match(r"[A-Za-z_]", s) else "x" + s


def strip_tags(h: str) -> str:
    return htmllib.unescape(re.sub(r"<[^>]+>", "", h))


# Classes the template stylesheet defines for layout (hanging indents, spacing) are kept when the source uses them.
KEEP_CLASSES = set(re.findall(r"\.([A-Za-z][\w-]*)", (Path(__file__).resolve().parent / "template" /
                                                     "stylesheet.css").read_text("utf-8"))) \
    - {"italics", "bold", "center", "right", "noindent"}


# ---------- converter for one document ----------
class Converter:
    def __init__(self, book_ctx, cur_path, styles):
        self.ctx, self.cur, self.styles = book_ctx, cur_path, styles
        self.used_ids = set()

    def flags(self, node):
        f = set()
        for c in node.attrs.get("class", "").split():
            f |= self.styles.get(c, set())
        if node.attrs.get("style"):
            f |= style_flags(node.attrs["style"])
        return f

    def new_id(self, raw):
        i = fix_id(raw)
        if not i or i in self.used_ids:
            return ""
        self.used_ids.add(i)
        return i

    def link(self, href):
        if not href:
            return None
        if re.match(r"^[a-z][\w+.-]*:", href, re.I):
            return href
        path, frag = urldefrag(href)
        frag = fix_id(unquote(frag)) if frag else ""
        target = posixpath.normpath(posixpath.join(posixpath.dirname(self.cur), unquote(path))) if path else self.cur
        new = self.ctx.path_map.get(target)
        if new is None:
            return None
        if target == self.cur and frag:
            return "#" + frag
        return new + ("#" + frag if frag else "")

    def image(self, src, alt=""):
        if not src:
            return ""
        target = posixpath.normpath(posixpath.join(posixpath.dirname(self.cur), unquote(src)))
        name = self.ctx.add_image(target)
        if not name:
            return ""
        return f'<img alt="{attr(alt or "")}" src="../Images/{attr(name)}" />'

    # inline content
    def inline(self, nodes):
        parts = []
        for ch in nodes:
            if isinstance(ch, str):
                parts.append(esc(re.sub(r"\s+", " ", ch)))
                continue
            tag = ch.tag
            if tag in SKIP or "hidden" in self.flags(ch):
                continue
            if tag == "br":
                parts.append("<br />")
                continue
            if tag == "img":
                parts.append(self.image(ch.attrs.get("src"), ch.attrs.get("alt", "")))
                continue
            if tag == "image":
                parts.append(self.image(ch.attrs.get("href")))
                continue
            inner = self.inline(ch.children)
            f = self.flags(ch)
            if tag in ("i", "em", "cite", "dfn", "var") or "i" in f:
                if inner.strip():
                    inner = f'<span class="italics">{inner}</span>'
            if tag in ("b", "strong") or "b" in f:
                if inner.strip():
                    inner = f'<span class="bold">{inner}</span>'
            if tag in ("sup", "sub"):
                inner = f"<{tag}>{inner}</{tag}>"
            if tag == "a":
                href = self.link(ch.attrs.get("href"))
                aid = self.new_id(ch.attrs.get("id") or ch.attrs.get("name"))
                a = (f' href="{attr(href)}"' if href else "") + (f' id="{aid}"' if aid else "")
                inner = f"<a{a}>{inner}</a>" if a else inner
            elif ch.attrs.get("id"):
                sid = self.new_id(ch.attrs["id"])
                if sid:
                    inner = f'<span id="{sid}">{inner}</span>'
            if tag in BLOCKLIKE:
                inner = f" {inner} "
            parts.append(inner)
        return "".join(parts)

    @staticmethod
    def has_block(node):
        return any(isinstance(c, Node) and (c.tag in BLOCKLIKE) for c in node.children)

    def walk(self, node, quote, out, pending):
        run = []

        def flush(f=frozenset()):
            if run:
                h = self.inline(run).strip()
                run.clear()
                if strip_tags(h).strip() or "<img" in h:
                    out.append({"t": "p", "html": h, "quote": quote, "flags": set(f), "anchors": pending[:]})
                    pending.clear()

        for ch in node.children:
            if isinstance(ch, str):
                run.append(ch)
                continue
            tag = ch.tag
            if tag in SKIP or "hidden" in self.flags(ch):
                continue
            if tag not in BLOCKLIKE:
                run.append(ch)
                continue
            flush()
            if ch.attrs.get("id"):
                i = self.new_id(ch.attrs["id"])
                if i:
                    pending.append(i)
            f = self.flags(ch)
            if tag in HEADINGS:
                h = self.inline(ch.children).strip()
                if strip_tags(h).strip() or "<img" in h:
                    out.append({"t": "h", "level": int(tag[1]), "html": h, "anchors": pending[:]})
                    pending.clear()
            elif tag == "p" or (tag in CONTAINERS and not self.has_block(ch)):
                h = self.inline(ch.children).strip()
                if strip_tags(h).strip() or "<img" in h:
                    classes = ch.attrs.get("class", "").split()
                    out.append({"t": "p", "html": h, "quote": quote, "flags": f, "anchors": pending[:],
                                "keep": [c for c in classes if c in KEEP_CLASSES],
                                "noindent": "noindent" in classes})
                    pending.clear()
            elif tag == "blockquote":
                self.walk(ch, True, out, pending)
            elif tag in ("ul", "ol"):
                items = [self.inline(li.children).strip() for li in ch.children
                         if isinstance(li, Node) and li.tag == "li"]
                items = [i for i in items if strip_tags(i).strip() or "<img" in i]
                if items:
                    out.append({"t": "list", "tag": tag, "items": items, "anchors": pending[:]})
                    pending.clear()
            elif tag == "hr":
                out.append({"t": "hr"})
            elif tag == "pre":
                out.append({"t": "pre", "html": esc(ch.text()), "anchors": pending[:]})
                pending.clear()
            elif tag == "table":
                rows = []
                for tr in (n for n in ch.iter() if n.tag == "tr"):
                    cells = [f"<td>{self.inline(td.children).strip()}</td>" for td in tr.children
                             if isinstance(td, Node) and td.tag in ("td", "th")]
                    if cells:
                        rows.append("<tr>" + "".join(cells) + "</tr>")
                if rows:
                    out.append({"t": "raw", "html": "<table>\n" + "\n".join(rows) + "\n</table>",
                                "anchors": pending[:]})
                    pending.clear()
            else:
                self.walk(ch, quote, out, pending)
        flush()


# ---------- broken paragraphs (EPUBs made from PDFs) ----------
def _key(text):
    return re.sub(r"[^a-z]", "", text.lower())


def _starts_lower(t):
    return t.lstrip("“‘\"'( ")[:1].islower()


def is_broken(blocks):
    ps = [b for b in blocks if b["t"] == "p" and not b.get("quote") and not (b["flags"] & {"center", "right"})]
    if len(ps) < 10:
        return False
    open_end = sum(1 for b in ps if not strip_tags(b["html"]).rstrip().endswith(TERMINAL))
    lower_start = sum(1 for b in ps if _starts_lower(strip_tags(b["html"])))
    # a real broken-lines file has many open endings AND many paragraphs starting mid-sentence
    return open_end / len(ps) >= 0.3 and lower_start / len(ps) >= 0.15


def running_heads(all_blocks):
    """Short lines that repeat many times across the book are running headers."""
    from collections import Counter
    c = Counter()
    for blocks in all_blocks:
        for b in blocks:
            if b["t"] == "p":
                t = re.sub(r"^\d+\s+|\s+\d+$", "", strip_tags(b["html"]).strip())
                if 0 < len(t.split()) <= 10:
                    c[_key(t)] += 1
    return {k for k, n in c.items() if n >= 3 and len(k) >= 4}


SMALL_WORDS = {"a", "an", "the", "and", "or", "of", "in", "on", "for", "to", "as", "at", "by", "with", "from",
               "into", "vs", "versus", "de", "la", "le", "von", "van", "der"}
HEADING_RE = re.compile(r"^((\d{1,2}|[IVXLC]{1,6})\.\s+\S.*|[^a-z]*[A-Z]{3,}[^a-z]*)$")


def repair(blocks, heads=frozenset()):
    if not is_broken(blocks):
        return blocks, False
    from difflib import SequenceMatcher
    out = []
    for b in blocks:
        text = strip_tags(b.get("html", "")).strip()
        if b["t"] == "p" and re.fullmatch(r"\d{1,4}", text):
            continue                                    # stray page number
        if b["t"] == "p" and len(text.split()) <= 10:
            k = _key(re.sub(r"^\d+\s+|\s+\d+$", "", text))
            if k in heads or any(SequenceMatcher(None, k, h).ratio() >= 0.88 for h in heads):
                continue                                # running header (also with OCR typos)
            if HEADING_RE.match(text) and not text.endswith((",", ";")) and not b.get("keep"):
                out.append({"t": "h", "level": 3, "html": b["html"], "anchors": b.get("anchors", []),
                            "open": True})
                continue
            last = out[-1] if out else None
            if last and last.get("open") and len(text.split()) <= 6 and not text.endswith(TERMINAL) \
                    and all(w[:1].isupper() or w.lower() in SMALL_WORDS for w in text.split()):
                last["html"] = last["html"].rstrip() + " " + b["html"]   # heading wrapped onto a 2nd line
                last["open"] = False
                continue
        if out and out[-1].get("open"):
            out[-1]["open"] = False
        prev = out[-1] if out else None
        if prev and prev["t"] == "p" and b["t"] == "p" and not prev.get("quote") and not b.get("quote") \
                and not prev.get("keep") and not b.get("keep") \
                and not (prev["flags"] & {"center", "right"}) and not (b["flags"] & {"center", "right"}):
            pt = strip_tags(prev["html"]).rstrip()
            # join when the next line starts mid-sentence, or the previous one stops on a word, comma or hyphen
            if _starts_lower(text) or (not pt.endswith(TERMINAL) and re.search(r"[^\W\d_,;-]$|[,;-]$", pt)):
                if re.search(r"[^\W\d_]-$", pt) and _starts_lower(text):
                    prev["html"] = re.sub(r"-\s*$", "", prev["html"].rstrip()) + b["html"]
                else:
                    prev["html"] = prev["html"].rstrip() + " " + b["html"]
                prev["anchors"] = prev.get("anchors", []) + b.get("anchors", [])
                continue
        out.append(b)
    return out, True


def render(blocks):
    heads = [b for b in blocks if b["t"] == "h"]
    title_h = min(heads, key=lambda b: b["level"]) if heads else None   # first top-level heading
    seen_title = False
    after = heads[heads.index(title_h) + 1:] if title_h else []
    levels = sorted({b["level"] for b in after})
    lmap = {lv: ("h3" if n == 0 else "h4") for n, lv in enumerate(levels)}
    out, prev, in_quote = [], "start", False

    def ids(b, base=""):
        a = b.get("anchors") or []
        if not a:
            return "", ""
        return f' id="{a[0]}"', "".join(f'<span id="{x}"></span>' for x in a[1:])

    for b in blocks:
        t = b["t"]
        q = bool(b.get("quote")) and t == "p"
        if in_quote and not q:
            out.append("  </blockquote>")
            in_quote = False
        if q and not in_quote:
            out.append("  <blockquote>")
            in_quote = True
        idattr, extra = ids(b)
        if t == "h":
            if b is title_h:
                tag, seen_title = "h1", True
            elif not seen_title:
                tag = "h2"                    # label printed above the title, e.g. "3rd Lecture"
            else:
                tag = lmap.get(b["level"], "h3")
            out.append(f"  <{tag}{idattr}>{extra}{b['html']}</{tag}>")
        elif t == "p":
            cls = []
            if "center" in b["flags"]:
                cls.append("center")
            elif "right" in b["flags"]:
                cls.append("right")
            elif (prev in ("start", "h", "hr", "list", "raw") or q or b.get("noindent")) and not b.get("keep"):
                cls.append("noindent")
            cls += [c for c in b.get("keep", []) if c not in cls]
            c = f' class="{" ".join(cls)}"' if cls else ""
            out.append(f"  {'  ' if q else ''}<p{c}{idattr}>{extra}{b['html']}</p>")
        elif t == "list":
            items = "\n".join(f"    <li>{i}</li>" for i in b["items"])
            out.append(f"  <{b['tag']}{idattr}>\n{items}\n  </{b['tag']}>")
        elif t == "hr":
            out.append("  <hr />")
        elif t == "pre":
            out.append(f"  <pre{idattr}>{b['html']}</pre>")
        elif t == "raw":
            if idattr:
                out.append(f'  <p class="noindent"{idattr}></p>')
            out.append("  " + b["html"])
        prev = t
    if in_quote:
        out.append("  </blockquote>")
    if not out:
        out.append('  <p class="noindent"></p>')
    return "\n\n".join(out)


# ---------- whole book ----------
class _Ctx:
    def __init__(self, z, manifest):
        self.z, self.manifest = z, manifest
        self.path_map, self.images, self._img_names = {}, {}, {}

    def add_image(self, path):
        if path in self._img_names:
            return self._img_names[path]
        try:
            data = self.z.read(path)
        except KeyError:
            return ""
        base = re.sub(r"[^\w.-]", "_", posixpath.basename(path)) or "image"
        name, n = base, 1
        while name in self.images or name.startswith("cover."):
            stem, _, ext = base.rpartition(".")
            name = f"{stem}_{n}.{ext}"
            n += 1
        self.images[name] = data
        self._img_names[path] = name
        return name


def _read_text(z, path):
    raw = z.read(path)
    m = re.search(rb'encoding=["\']([\w-]+)', raw[:200])
    try:
        return raw.decode(m.group(1).decode() if m else "utf-8")
    except (LookupError, UnicodeDecodeError):
        return raw.decode("utf-8", "replace")


def _nav_from_ncx(z, path):
    root = ET.fromstring(z.read(path))
    base = posixpath.dirname(path)

    def points(el):
        out = []
        for np in el.findall("ncx:navPoint", NS):
            label = (np.findtext("ncx:navLabel/ncx:text", "", NS) or "").strip()
            src = np.find("ncx:content", NS)
            href = src.get("src", "") if src is not None else ""
            out.append((label, posixpath.normpath(posixpath.join(base, unquote(urldefrag(href)[0]))),
                        urldefrag(href)[1], points(np)))
        return out
    nm = root.find("ncx:navMap", NS)
    return points(nm) if nm is not None else []


def _nav_from_xhtml(z, path):
    root = parse_html(_read_text(z, path))
    base = posixpath.dirname(path)
    nav = next((n for n in root.iter() if n.tag == "nav" and "toc" in n.attrs.get("type", "")), None) or \
        next((n for n in root.iter() if n.tag == "nav"), None)
    if nav is None:
        return []

    def items(ol):
        out = []
        for li in (c for c in ol.children if isinstance(c, Node) and c.tag == "li"):
            a = next((n for n in li.iter() if n.tag in ("a", "span")), None)
            sub = next((c for c in li.children if isinstance(c, Node) and c.tag == "ol"), None)
            href = a.attrs.get("href", "") if a is not None else ""
            out.append((re.sub(r"\s+", " ", a.text()).strip() if a is not None else "",
                        posixpath.normpath(posixpath.join(base, unquote(urldefrag(href)[0]))) if href else "",
                        urldefrag(href)[1], items(sub) if sub is not None else []))
        return out
    ol = next((n for n in nav.iter() if n.tag == "ol"), None)
    return items(ol) if ol is not None else []


def load(path: Path, title=None, author=None, subtitle=None, cover=None):
    notes = []
    z = zipfile.ZipFile(path)
    cont = ET.fromstring(z.read("META-INF/container.xml"))
    opf_path = cont.find(".//c:rootfile", NS).get("full-path")
    opf = ET.fromstring(z.read(opf_path))
    base = posixpath.dirname(opf_path)

    def full(href):
        return posixpath.normpath(posixpath.join(base, unquote(href)))

    md = opf.find("opf:metadata", NS)
    manifest = {}
    for it in opf.find("opf:manifest", NS):
        manifest[it.get("id")] = {"path": full(it.get("href")), "type": it.get("media-type", ""),
                                  "props": it.get("properties", "")}
    spine_el = opf.find("opf:spine", NS)
    spine = [manifest[i.get("idref")]["path"] for i in spine_el if i.get("idref") in manifest
             and i.get("linear", "yes") != "no" and "html" in manifest[i.get("idref")]["type"]]

    # cover image
    cover_path = None
    for m in md.iter("{%s}meta" % NS["opf"]):
        if m.get("name") == "cover" and m.get("content") in manifest:
            cover_path = manifest[m.get("content")]["path"]
    for it in manifest.values():
        if "cover-image" in it["props"]:
            cover_path = it["path"]
    guide_el = opf.find("opf:guide", NS)
    guide = {r.get("type"): full(urldefrag(r.get("href"))[0])
             for r in (list(guide_el) if guide_el is not None else [])}

    # navigation
    nav_doc = next((it["path"] for it in manifest.values() if "nav" in it["props"].split()), None)
    ncx_id = spine_el.get("toc")
    src_nav = []
    if nav_doc:
        src_nav = _nav_from_xhtml(z, nav_doc)
    if not src_nav and ncx_id in manifest:
        src_nav = _nav_from_ncx(z, manifest[ncx_id]["path"])

    # pages we replace: cover page, old contents page
    drop = set()
    if guide.get("cover"):
        drop.add(guide["cover"])
    if spine:
        first = parse_html(_read_text(z, spine[0]))
        if not re.sub(r"\s+", "", first.text()) and any(n.tag in ("img", "image") for n in first.iter()):
            drop.add(spine[0])
            if not cover_path:
                img = next(n for n in first.iter() if n.tag in ("img", "image"))
                cover_path = posixpath.normpath(posixpath.join(posixpath.dirname(spine[0]),
                                                               unquote(img.attrs.get("src") or img.attrs.get("href", ""))))
    toc_page = None
    for cand in (guide.get("toc"), nav_doc):
        if cand in spine:
            drop.add(cand)
            toc_page = toc_page or cand
    keep = [p for p in spine if p not in drop]

    ctx = _Ctx(z, manifest)
    for n, p in enumerate(keep, 1):
        ctx.path_map[p] = f"{n:02d}.xhtml"

    styles = {}
    for it in manifest.values():
        if it["type"] == "text/css":
            try:
                styles.update(css_classes(_read_text(z, it["path"])))
            except KeyError:
                pass

    book = Book(title=title or (md.findtext("dc:title", "", NS) or path.stem).strip(),
                author=author or (md.findtext("dc:creator", "", NS) or "Unknown").strip(),
                subtitle=subtitle or "", language=(md.findtext("dc:language", "en", NS) or "en").strip(),
                identifier=str(uuid.uuid4()), make_titlepage=False)

    first_heading = {}
    repaired = 0
    converted = {}
    for p in keep:
        text = _read_text(z, p)
        root = parse_html(text)
        local = dict(styles)
        for st in (n for n in root.iter() if n.tag == "style"):
            local.update(css_classes(st.text()))
        body = next((n for n in root.iter() if n.tag == "body"), root)
        conv = Converter(ctx, p, local)
        blocks, pending = [], []
        conv.walk(body, False, blocks, pending)
        converted[p] = blocks
    heads = running_heads([b for b in converted.values() if is_broken(b)])
    for p in keep:
        blocks, fixed = repair(converted[p], heads)
        repaired += fixed
        h = next((b for b in blocks if b["t"] == "h"), None)
        first_heading[p] = re.sub(r"\s+", " ", strip_tags(h["html"])).strip() if h else ""
        book.sections.append(Section(ctx.path_map[p], first_heading[p] or book.title, render(blocks)))

    # navigation tree mapped onto new files
    def map_nav(items):
        out = []
        for label, target, frag, kids in items:
            new = ctx.path_map.get(target)
            children = map_nav(kids)
            if new is None:
                out.extend(children)
                continue
            href = "Text/" + new + (f"#{fix_id(frag)}" if frag else "")
            out.append(NavPoint(label or first_heading.get(target) or new, href, children))
        return out
    book.nav = map_nav(src_nav)
    if not book.nav:
        book.nav = [NavPoint(first_heading[p], "Text/" + ctx.path_map[p]) for p in keep if first_heading[p]]
        notes.append("no table of contents in the source; built one from chapter headings")
    for sec in book.sections:
        lbl = next((n.label for n in book.nav if n.href.split("#")[0] == "Text/" + sec.filename), None)
        if lbl:
            sec.title = lbl

    # where the generated Contents page goes
    if toc_page and toc_page in spine:
        after = [p for p in spine[:spine.index(toc_page)] if p in ctx.path_map]
        book.toc_index = len(after)
    else:
        first_target = book.nav[0].href.split("#")[0][len("Text/"):] if book.nav else None
        names = [s.filename for s in book.sections]
        book.toc_index = names.index(first_target) if first_target in names else 0

    if cover:
        cp = Path(cover)
        book.cover = (cp.read_bytes(), "png" if cp.suffix.lower() == ".png" else "jpg")
    elif cover_path:
        try:
            data = z.read(cover_path)
            ext = cover_path.rsplit(".", 1)[-1].lower()
            if ext not in ("jpg", "jpeg", "png"):
                import pymupdf
                data, ext = pymupdf.Pixmap(data).tobytes("png"), "png"
            book.cover = (data, "jpg" if ext == "jpeg" else ext)
        except (KeyError, RuntimeError):
            notes.append("cover image could not be read")
    book.images = ctx.images
    if repaired:
        notes.append(f"rejoined broken paragraphs in {repaired} file(s)")
    notes.append(f"{len(book.sections)} content file(s), {len(book.images)} image(s)")
    return book, notes
