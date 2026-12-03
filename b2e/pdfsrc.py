"""PDF input: page images (cover, report) and the per-page readings in the work folder."""
import json
from pathlib import Path

import pymupdf

from . import glm


class PdfSource:
    def __init__(self, path, work: Path):
        self.path = Path(path)
        self.doc = pymupdf.open(str(path))
        self.work = work
        self.n = len(self.doc)
        for d in ("img", "glm", "edits"):
            (work / d).mkdir(parents=True, exist_ok=True)

    def render(self, i: int, dpi: int = 100) -> Path:
        f = self.work / "img" / f"p{i + 1:04d}.png"
        if not f.exists():
            f.write_bytes(self.doc[i].get_pixmap(dpi=dpi).tobytes("png"))
        return f

    def render_jpeg(self, i: int, height=1600) -> bytes:
        page = self.doc[i]
        zoom = height / page.rect.height
        return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("jpg", jpg_quality=88)


def load_rec(work: Path, i: int):
    f = work / "glm" / f"p{i + 1:04d}.json"
    return json.loads(f.read_text("utf-8")) if f.exists() else None


def load_page(work: Path, i: int, kind: str = "text"):
    """Page index i as Markdown: a hand edit (edits/pNNNN.md) wins over the GLM reading."""
    rec = load_rec(work, i)
    # first-line indent of the page's first paragraph; None = not measurable. 'uses_indent': some
    # paragraph on the page is indented (if none in a whole chapter, its style has no indents)
    indent = rec.get("indent") if rec else None
    uses = any((rec or {}).get("box_indent", {}).values())
    edit = work / "edits" / f"p{i + 1:04d}.md"
    if edit.exists():
        return {"md": edit.read_text("utf-8"), "indent": indent, "uses_indent": uses, "edited": True}
    if rec is None:
        return None
    md = glm.page_markdown(rec, kind)
    f = work / "glm" / f"p{i + 1:04d}.md"              # the copy to start an edit from
    if not f.exists() or f.read_text("utf-8") != md:
        f.write_text(md, "utf-8")
    return {"md": md, "indent": indent, "uses_indent": uses}
