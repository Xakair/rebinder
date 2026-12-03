# How book2epub works

## 1. How it works now

```mermaid
flowchart TD
    IN[/"PDF or EPUB"/] --> KIND{{"Which kind?"}}

    KIND -->|EPUB| E1["Read chapters, text, italics,<br/>footnotes, links, images"]
    E1 --> E2["Repair EPUBs made badly from PDFs:<br/>join lines, remove page headers"]
    E2 --> WRITE

    KIND -->|PDF| CFG["book.json<br/>title, author, chapters from bookmarks"]
    CFG --> PAGES

    subgraph PAGES["For every page"]
        IMG["Page photo"] --> AI["Local AI · qwen3.5 9B · GPU<br/>writes text + italics, headings, footnotes"]
        REF["Reference text<br/>PDF text layer · or Tesseract if the PDF has none"]
        AI --> CMP{{"Compare<br/>word by word"}}
        REF --> CMP
        CMP -->|"agrees"| SAVE["Save the reading<br/>(never re-read unless asked)"]
        CMP -->|"lines missing"| AGAIN["AI reads again, sharper"]
        AGAIN --> STILL{{"Still wrong?"}}
        STILL -->|no| SAVE
        STILL -->|yes| BIG["Bigger AI · 27B reads it"] --> SAVE
    end

    SAVE --> FIX["Apply your fixes<br/>edits/ pages · corrections.txt"]
    FIX --> ASM["Assemble the book<br/>remove headers and page numbers · join paragraphs across pages<br/>link footnotes · split chapters"]
    ASM --> WRITE["Write the EPUB in the reference book's style"]
    WRITE --> CHECK["epubcheck"] --> REPORT["report.html<br/>pages to review"]
```

## 2. The plan: a word-correction step

Everything above stays. Two things are added: Tesseract reads every page, and one rule fixes words.

```mermaid
flowchart TD
    AI["AI reading<br/>(structure + words)"]
    LAYER["PDF text layer"]
    TESS["Tesseract<br/>every page · CPU · ~1.5 s"]:::new

    AI --> LINE["Line up all three<br/>word by word"]:::new
    LAYER --> LINE
    TESS --> LINE

    LINE --> Q1{{"Do the text layer and<br/>Tesseract agree on a word<br/>that differs from the AI?"}}:::new
    Q1 -->|no| KEEP["Keep the AI's word"]
    Q1 -->|yes| Q2{{"Same word if accents<br/>are ignored?<br/>Böhm = Bohm"}}:::new
    Q2 -->|yes| KEEP
    Q2 -->|no| Q3{{"Is their word<br/>a real word?<br/>not 'ot', 'ineflicient'"}}:::new
    Q3 -->|no| KEEP
    Q3 -->|yes| USE["Use their word<br/>or put the dropped word back"]:::new
    USE --> LOG["List every change in report.html<br/>with the scan next to it"]:::new
    KEEP --> ASM["Assemble the book, as before"]
    LOG --> ASM

    classDef new stroke-width:2px,stroke-dasharray:5 3
```

## 3. Steps to build it

```mermaid
flowchart TD
    subgraph R1[" "]
        direction LR
        S1["1 · Tesseract on every page<br/>CPU, while the AI uses the GPU"] --> S2["2 · English word list<br/>+ the book's own words"] --> S3["3 · The correction rule<br/>your edits/ pages still win"]
    end
    subgraph R2[" "]
        direction LR
        S4["4 · Report: each change<br/>with a crop of the scan"] --> S5["5 · Test on this book<br/>fix the ~15 known errors,<br/>break none"] -.-> S6["Later, optional:<br/>italics pass"]
    end
    R1 --> R2
    style R1 fill:none,stroke:none
    style R2 fill:none,stroke:none
    style S6 stroke-dasharray:5 3
```
