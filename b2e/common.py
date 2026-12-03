"""Shared text helpers: escaping, typography, Markdown-inline to XHTML, tokenizing."""
import html
import re
from dataclasses import dataclass, field

# Characters that can end a finished sentence/paragraph (after stripping footnote refs).
TERMINAL = tuple('.!?:"”’\')]…')


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def attr(s: str) -> str:
    return html.escape(s, quote=True)


def smart_quotes(s: str) -> str:
    """Turn straight quotes into typographic ones (conservative)."""
    if '"' not in s and "'" not in s:
        return s
    s = re.sub(r"(\w)'(\w)", "\\1’\\2", s)                 # don't, Bismarck's
    s = re.sub(r"(^|[\s(\[{—–-])'", "\\1‘", s)
    s = s.replace("'", "’")
    s = re.sub(r'(^|[\s(\[{—–-])"', '\\1“', s)
    s = s.replace('"', '”')
    return s


def typography(s: str) -> str:
    s = re.sub(r"\s*---?\s*", "—", s) if "--" in s else s
    s = s.replace("­", "")
    return smart_quotes(s)


_ITAL_STAR = re.compile(r"(?<![\w*\\])\*(?![\s*])(.+?)(?<![\s\\])\*(?![\w*])")
_ITAL_US = re.compile(r"(?<![\w\\])_(?![\s_])(.+?)(?<![\s\\])_(?!\w)")
_BOLD = re.compile(r"\*\*(?!\s)(.+?)(?<!\s)\*\*")
FN_TOKEN = re.compile("\x01(\\d+)\x02")


def md_inline(s: str) -> str:
    """Markdown-ish inline text (from the vision model) -> XHTML fragment.

    Footnote references must already be replaced by \\x01<id>\\x02 tokens.
    """
    s = esc(typography(s.strip()))
    s = _BOLD.sub(r'<span class="bold">\1</span>', s)
    s = _ITAL_STAR.sub(r'<span class="italics">\1</span>', s)
    s = _ITAL_US.sub(r'<span class="italics">\1</span>', s)
    s = s.replace("\\*", "*").replace("\\_", "_")
    s = FN_TOKEN.sub(lambda m: f'<a href="#fn{m[1]}" id="ft{m[1]}">[{m[1]}]</a>', s)
    s = re.sub("\x05(\\d+)\x06", lambda m: f'<a href="#fn{m[1]}">[{m[1]}]</a>', s)
    return s


def plain_text(s: str) -> str:
    """Strip our Markdown markers to get the bare words (for titles, comparisons)."""
    s = FN_TOKEN.sub("", s)
    s = re.sub(r"\[\^\w+\]:?", "", s)
    s = s.replace("**", "").replace("*", "").replace("\\", "")
    s = re.sub(r"^\s*#+\s*", "", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_tokens(text: str) -> list:
    """Lower-case word tokens, insensitive to hyphenation and punctuation."""
    text = re.sub(r"\[\^\w+\]:?", " ", text)
    text = re.sub(r"(\w)[-­]\s*\n\s*(\w)", r"\1\2", text)
    text = re.sub(r"[-­]", "", text)
    text = re.sub(r"[*#>_—–]", " ", text)
    return re.findall(r"[^\W_]+", text.lower())


ROMAN = re.compile(r"^(?=[ivxlcdm]+$)m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$", re.I)


def is_page_number(tok: str) -> bool:
    tok = tok.strip(".,·•-–— ")
    return bool(tok) and (tok.isdigit() and len(tok) <= 4 or bool(ROMAN.match(tok)) and len(tok) <= 6)


def ends_terminal(text: str) -> bool:
    t = FN_TOKEN.sub("", text).rstrip()
    t = re.sub(r"\[\^\w+\]$", "", t).rstrip(" *")
    return t.endswith(TERMINAL)


@dataclass
class NavPoint:
    label: str
    href: str                    # relative to OEBPS, e.g. "Text/03.xhtml#s2"
    children: list = field(default_factory=list)


@dataclass
class Section:
    filename: str                # e.g. "03.xhtml"
    title: str                   # <title> and fallback label
    body: str                    # XHTML for inside <body>
    in_toc: bool = True


@dataclass
class Book:
    title: str
    author: str
    subtitle: str = ""
    language: str = "en"
    identifier: str = ""
    cover: tuple = None          # (bytes, "jpg"|"png")
    make_titlepage: bool = True
    titlepage_extra: list = field(default_factory=list)   # extra centered lines (edition, etc.)
    sections: list = field(default_factory=list)
    toc_index: int = 0           # insert generated Contents page before sections[toc_index]
    nav: list = field(default_factory=list)                # NavPoint tree
    images: dict = field(default_factory=dict)             # name -> bytes
