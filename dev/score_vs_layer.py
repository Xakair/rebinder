import zipfile, re, html, difflib, sys, unicodedata
import pymupdf
d = pymupdf.open(sys.argv[1])
def noacc(w): return "".join(c for c in unicodedata.normalize("NFD", w) if not unicodedata.combining(c))
def toks(s):
    s = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", s)
    return [w for w in (re.sub(r"[^\w]", "", noacc(t).lower()) for t in re.split(r"[\s—–-]+", s)) if w and not w.isdigit()]
layer = toks("\n".join(p.get_text() for p in d))
for f in sys.argv[2:]:
    z = zipfile.ZipFile(f)
    s = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", z.read(n).decode())) for n in sorted(z.namelist())
                 if n.startswith("OEBPS/Text/") and n[-8:-6].isdigit())
    s = re.sub(r"\[\d+\]", " ", s)
    e = toks(s)
    sm = difflib.SequenceMatcher(None, layer, e, autojunk=False)
    reps = [(" ".join(layer[i1:i2]), " ".join(e[j1:j2])) for op, i1, i2, j1, j2 in sm.get_opcodes()
            if op == "replace" and i2 - i1 <= 2 and j2 - j1 <= 2 and "".join(layer[i1:i2]) != "".join(e[j1:j2])]
    print(f"== {f}: {len(e)} words, {len(reps)} short word substitutions vs text layer")
    print("   ", "; ".join(f"{a}->{b}" for a, b in reps))
