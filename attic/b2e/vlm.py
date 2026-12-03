"""Local vision-language model (Ollama) that reads page images."""
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request

HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not HOST.startswith("http"):
    HOST = "http://" + HOST

_COMMON = """You are transcribing a scanned page of a printed book into Markdown so it can become an e-book.
Copy the text exactly, word for word. Never correct, modernize, translate, summarize or add anything.
Keep the original spelling, accents and punctuation (use real characters such as é, ö, —, “ ”).
Leave out the running header at the top of the page and the page number."""

PROMPTS = {
    "text": _COMMON + """
Rules:
- Join the printed lines into paragraphs. A new paragraph starts where a line is indented (or after a gap). Put one blank line between paragraphs.
- Remove hyphens that only split a word at the end of a line (\"ma- turity\" -> \"maturity\"), but keep real hyphens (\"self-styled\").
- Italic words: wrap in *single asterisks*. Bold words: **double asterisks**.
- Chapter titles: start the line with # . Section headings inside the text: start with ## .
- Indented block quotations: start every line of the quotation with > .
- Footnotes printed at the bottom of the page go last, each on its own line starting with [^N]: (N = 1, 2, 3 in order of appearance). Mark the matching reference in the text, where the asterisk, dagger or number appears, as [^N].
- If the footnote area begins with text that continues a footnote from the previous page, put that text first in the footnote area on a line starting with [^cont]: .
- A paragraph that is cut off at the bottom of the page simply stops there; do not finish it.
- If the page is blank, output nothing.
Output only the Markdown.""",
    "plain": _COMMON + """
Rules:
- Keep every printed line as its own line. Put one blank line where there is a visible gap between groups of lines.
- Italic words: wrap in *single asterisks*. Headings: start with ## .
Output only the Markdown.""",
    "index": _COMMON + """
This is an index or list page.
Rules:
- One entry per line. If an entry wraps onto a second printed line, join it back into one line.
- Sub-entries (printed indented under a main entry): start the line with two spaces per indentation level.
- Italic words: wrap in *single asterisks*.
Output only the text.""",
    "titlepage": """Read this book title page / cover. Reply with only a JSON object with these keys:
{"title": "...", "subtitle": "...", "author": "...", "edition": "...", "publisher": "..."}
Use "" for anything not printed on the page. Copy the words exactly as printed (normal capitalization if printed in all capitals).""",
}

RETRY_NOTE = "\nBe careful to include every single line of the page; do not skip or repeat anything."


class VLMError(RuntimeError):
    pass


def _request(path, body=None, timeout=900):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(HOST + path, data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.URLError as e:
        raise VLMError(f"Cannot reach Ollama at {HOST} ({e}). Start Ollama and try again.") from e


def check_model(model: str):
    tags = _request("/api/tags", timeout=15)
    names = {m["name"]: m for m in tags.get("models", [])}
    m = names.get(model) or names.get(model + ":latest")
    if not m:
        raise VLMError(f"Model '{model}' is not installed in Ollama. Installed: {', '.join(names) or 'none'}.\n"
                       f"Install it with:  ollama pull {model}")
    caps = m.get("capabilities")
    if caps is not None and "vision" not in caps:
        raise VLMError(f"Model '{model}' cannot read images (no 'vision' capability).")


def pick_fallback(model: str):
    """Largest installed vision model other than `model` (used for pages the main model gets wrong)."""
    try:
        tags = _request("/api/tags", timeout=15).get("models", [])
    except VLMError:
        return None
    cands = [m for m in tags if m["name"] not in (model, model + ":latest")
             and "vision" in (m.get("capabilities") or [])]
    if not cands:
        return None
    return max(cands, key=lambda m: m.get("size", 0))["name"]


def clean_output(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = text.strip()
    m = re.match(r"^```[a-zA-Z]*\n(.*?)\n?```$", text, re.S)
    if m:
        text = m.group(1)
    return text.strip()


def looks_runaway(text: str) -> bool:
    lines = [l.strip() for l in text.splitlines() if len(l.strip()) > 25]
    if len(lines) != len(set(lines)) and len(lines) - len(set(lines)) >= 2:
        return True
    return bool(re.search(r"(\b\w+\b[\s,]+)\1{6,}", text))


def read_page(model: str, png: bytes, kind: str, retry=False, num_predict=4096) -> dict:
    prompt = PROMPTS[kind] + (RETRY_NOTE if retry else "")
    body = {
        "model": model, "stream": False, "think": False, "keep_alive": "15m",
        "options": {"temperature": 0, "num_ctx": 8192, "num_predict": num_predict},
        "messages": [{"role": "user", "content": prompt,
                      "images": [base64.b64encode(png).decode()]}],
    }
    t = time.time()
    r = _request("/api/chat", body)
    text = clean_output(r.get("message", {}).get("content", ""))
    return {
        "md": text,
        "seconds": round(time.time() - t, 1),
        "truncated": r.get("done_reason") == "length",
        "runaway": looks_runaway(text),
    }


def read_titlepage(model: str, png: bytes) -> dict:
    out = read_page(model, png, "titlepage", num_predict=600)["md"]
    m = re.search(r"\{.*\}", out, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        data = {}
    return {k: str(data.get(k, "") or "").strip() for k in ("title", "subtitle", "author", "edition", "publisher")}
