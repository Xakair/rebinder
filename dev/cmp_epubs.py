import zipfile, re, sys, difflib, html
def load(p):
    z = zipfile.ZipFile(p)
    files = sorted(n for n in z.namelist() if n.startswith("OEBPS/Text/") and n.endswith(".xhtml"))
    out = {}
    for n in files:
        x = z.read(n).decode("utf-8")
        out[n] = x
    return out
a, b = load(sys.argv[1]), load(sys.argv[2])
def stats(d):
    allx = "".join(d.values())
    return dict(files=len(d), p=allx.count("<p"), h=len(re.findall(r"<h[1-6]", allx)), notes=len(re.findall(r'id="fn\d+"|id="footnote', allx)),
                refs=len(re.findall(r'href="#[^"]*fn', allx)), em=allx.count("<em>")+allx.count("<i>"))
print("old", stats(a)); print("new", stats(b))
def words(d):
    t = html.unescape(re.sub(r"<[^>]+>", " ", " ".join(re.sub(r"(?s)^.*?<body", "", v) for v in d.values())))
    return t.split()
A, B = words(a), words(b)
norm = lambda w: re.sub(r"[^\w]", "", w.lower())
sm = difflib.SequenceMatcher(None, [norm(w) for w in A], [norm(w) for w in B], autojunk=False)
diffs = [(" ".join(A[i1:i2]), " ".join(B[j1:j2])) for op, i1, i2, j1, j2 in sm.get_opcodes() if op != "equal"]
print(len(A), len(B), "word diffs:", len(diffs))
for x in diffs: print("  old:", x[0][:90], "| new:", x[1][:90])
