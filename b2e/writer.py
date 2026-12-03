"""Write a Book as an EPUB 2 laid out like the reference book (Sigil-style)."""
import datetime
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .common import Book, attr, esc

TEMPLATE = Path(__file__).resolve().parent / "template"

XHTML = """<?xml version="1.0" encoding="utf-8" standalone="no"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN"
  "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">

<html xmlns="http://www.w3.org/1999/xhtml">
<head>
  <title>{title}</title>
  <link href="../Styles/stylesheet.css" rel="stylesheet" type="text/css" />
</head>

<body>
{body}
</body>
</html>
"""

CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
    <rootfiles>
        <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
   </rootfiles>
</container>
"""

MEDIA = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
         "svg": "image/svg+xml", "webp": "image/webp"}


def _check_xml(name, text):
    try:
        ET.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", text, flags=re.S).encode("utf-8"))
    except ET.ParseError as e:
        raise ValueError(f"Internal error: {name} is not well-formed XML ({e})") from e


def _img_size(data: bytes):
    try:
        import pymupdf
        pix = pymupdf.Pixmap(data)
        return pix.width, pix.height
    except Exception:
        return 780, 1170


def _ncx_points(nav, counter, indent=4):
    out = []
    pad = " " * indent
    for p in nav:
        counter[0] += 1
        n = counter[0]
        out.append(f'{pad}<navPoint id="navPoint-{n}" playOrder="{n}">\n'
                   f'{pad}  <navLabel>\n{pad}    <text>{esc(p.label)}</text>\n{pad}  </navLabel>\n'
                   f'{pad}  <content src="{attr(p.href)}" />')
        if p.children:
            out.append(_ncx_points(p.children, counter, indent + 2))
        out.append(f"{pad}</navPoint>")
    return "\n".join(out)


def _depth(nav):
    return 0 if not nav else 1 + max(_depth(p.children) for p in nav)


def write_epub(book: Book, out_path, *, stylesheet: str | None = None):
    files = []        # (zip path, bytes/str, media type, manifest id or None)
    spine = []        # manifest ids
    guide = []

    def add_page(name, title, body, spine_it=True):
        text = XHTML.format(title=esc(title), body=body)
        _check_xml(name, text)
        mid = "x" + name if name[0].isdigit() else name
        files.append((f"OEBPS/Text/{name}", text, "application/xhtml+xml", mid))
        if spine_it:
            spine.append(mid)

    if book.cover:
        data, ext = book.cover
        files.append((f"OEBPS/Images/cover.{ext}", data, MEDIA[ext], f"cover.{ext}"))
        w, h = _img_size(data)
        add_page("cover.xhtml", "Cover",
                 f'  <div>\n    <svg xmlns="http://www.w3.org/2000/svg" height="100%" '
                 f'preserveAspectRatio="xMidYMid meet" version="1.1" viewBox="0 0 {w} {h}" width="100%" '
                 f'xmlns:xlink="http://www.w3.org/1999/xlink">\n      <image height="{h}" width="{w}" '
                 f'xlink:href="../Images/cover.{ext}"></image>\n    </svg>\n  </div>')
        guide.append(("Text/cover.xhtml", "Cover", "cover"))

    if book.make_titlepage:
        body = [f'  <h1 class="sigil_not_in_toc">{esc(book.title)}</h1>']
        if book.subtitle:
            body.append(f'  <h3 class="sigil_not_in_toc">{esc(book.subtitle)}</h3>')
        for line in book.titlepage_extra:
            body.append(f'  <p class="center">{esc(line)}</p>')
        body.append(f'  <h3 class="sigil_not_in_toc">{esc(book.author)}</h3>')
        add_page("titlepage.xhtml", book.title, "\n\n".join(body))
        guide.append(("Text/titlepage.xhtml", "Title Page", "title-page"))

    def add_toc_page():
        lines = ['  <h1 class="sigil_not_in_toc">Contents</h1>']
        for p in book.nav:
            lines.append(f'  <p class="tocone"><a href="../{attr(p.href)}">{esc(p.label)}</a></p>')
        add_page("TOC.xhtml", "Contents", "\n\n".join(lines))
        guide.append(("Text/TOC.xhtml", "Table Of Contents", "toc"))

    for n, sec in enumerate(book.sections):
        if n == book.toc_index and book.nav:
            add_toc_page()
        add_page(sec.filename, sec.title, sec.body)
        if sec.title.lower().startswith("copyright"):
            guide.append((f"Text/{sec.filename}", "Copyright Page", "copyright-page"))
    if book.toc_index >= len(book.sections) and book.nav:
        add_toc_page()

    for name, data in book.images.items():
        ext = name.rsplit(".", 1)[-1].lower()
        files.append((f"OEBPS/Images/{name}", data, MEDIA.get(ext, "application/octet-stream"), "img_" + name))

    if stylesheet is None:
        stylesheet = (TEMPLATE / "stylesheet.css").read_text("utf-8")
    files.append(("OEBPS/Styles/stylesheet.css", stylesheet, "text/css", "stylesheet.css"))

    uid = f"urn:uuid:{book.identifier}"
    ncx = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN"
 "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head>
    <meta name="dtb:uid" content="{attr(uid)}" />
    <meta name="dtb:depth" content="{max(1, _depth(book.nav))}" />
    <meta name="dtb:totalPageCount" content="0" />
    <meta name="dtb:maxPageNumber" content="0" />
  </head>
  <docTitle>
    <text>{esc(book.title)}</text>
  </docTitle>
  <navMap>
{_ncx_points(book.nav, [0])}
  </navMap>
</ncx>
"""
    _check_xml("toc.ncx", ncx)
    files.append(("OEBPS/toc.ncx", ncx, "application/x-dtbncx+xml", "ncx"))

    manifest = "\n".join(f'    <item href="{attr(p[len("OEBPS/"):])}" id="{attr(mid)}" media-type="{mt}" />'
                         for p, _, mt, mid in files)
    cover_meta = f'\n    <meta name="cover" content="cover.{book.cover[1]}" />' if book.cover else ""
    sep = " " if book.subtitle[:1].islower() else ": "
    full_title = book.title + (sep + book.subtitle if book.subtitle else "")
    opf = f"""<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uuid" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier id="uuid" opf:scheme="UUID">{esc(uid)}</dc:identifier>
    <dc:title>{esc(full_title)}</dc:title>
    <dc:creator opf:role="aut">{esc(book.author)}</dc:creator>
    <dc:language>{esc(book.language)}</dc:language>
    <dc:date opf:event="modification">{datetime.date.today().isoformat()}</dc:date>{cover_meta}
  </metadata>
  <manifest>
{manifest}
  </manifest>
  <spine toc="ncx">
{chr(10).join(f'    <itemref idref="{attr(s)}" />' for s in spine)}
  </spine>
  <guide>
{chr(10).join(f'    <reference href="{attr(h)}" title="{attr(t)}" type="{ty}" />' for h, t, ty in guide)}
  </guide>
</package>
"""
    _check_xml("content.opf", opf)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        for p, data, _, _ in files:
            if isinstance(data, str):
                data = data.encode("utf-8")
            z.writestr(p, data, compress_type=zipfile.ZIP_DEFLATED)
    return out_path
