"""Turn a PDF resume into an editable LaTeX resume (Jake's template).

1. `read_pdf()`: PyMuPDF gives the text with light layout marks (headings, bold, bullets) and the
   PDF's links, so the model can tell sections, titles and bullets apart.
2. The `pdf_to_resume` model task sorts that text into sections and entries, copying the words
   exactly (context/pdf_to_resume.md). It writes no LaTeX.
3. `render_jake()` writes the LaTeX deterministically, escaping every string. Whatever the model
   returns, the result is safe and compiles, and JobPilot's extractor understands it.
4. `fidelity()` compares the result with the PDF: numbers the PDF doesn't have, and how much of
   the PDF's wording made it across. The user sees any problem before trusting the conversion.
"""
from __future__ import annotations

import re
from collections import Counter

import pymupdf as fitz

from .latex.apply import escape_latex
from .schemas import ImportedResume

MAX_PDF = 5_000_000
# Bullet glyphs seen in exported resumes, including Word's Symbol-font private-use characters.
BULLET = re.compile(r"^[\u2022\u00b7\u25aa\u25cf\u25e6\u2023\u27a2\u25ba\u2713\u2714\u25a0\u2043\u2219"
                    r"\uf0b7\uf0a7\uf076\uf0d8\uf0fc\uf06c\u2013\u2014*-]\s*")


class ScannedPDF(ValueError):
    pass


def read_pdf(data: bytes) -> dict:
    """{"text": plain text, "marked": text with layout marks, "links": [...], "pages": n}"""
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as e:
        raise ValueError(f"That file isn't a readable PDF ({str(e)[:80]}).")
    if doc.needs_pass:
        raise ValueError("That PDF is password-protected. Export it again without a password.")
    sizes: Counter = Counter()
    lines: list[tuple[float, bool, str]] = []
    links: list[str] = []
    for page in doc:
        for ln in page.get_links():
            uri = ln.get("uri")
            if uri and uri not in links:
                links.append(uri)
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                spans = [s for s in line["spans"] if s["text"].strip()]
                if not spans:
                    continue
                text = "".join(s["text"] for s in line["spans"]).strip()
                text = BULLET.sub("\u2022 ", text) if BULLET.match(text) and len(text) > 2 else text
                size = max(s["size"] for s in spans)
                bold = all(("bold" in s["font"].lower()) or (s["flags"] & 16) for s in spans)
                sizes[round(size, 1)] += len(text)
                lines.append((size, bold, text))
    plain = "\n".join(t for _, _, t in lines)
    if len(re.sub(r"\s", "", plain)) < 200:
        raise ScannedPDF("This PDF has no selectable text (it's probably a scan or an image). "
                         "Export it from Word, Google Docs or Canva as a text PDF, or upload the .tex.")
    body = sizes.most_common(1)[0][0] if sizes else 10
    marked = []
    for size, bold, text in lines:
        if size >= body * 1.6:
            marked.append(f"# {text}")
        elif size >= body * 1.12 or (bold and text.isupper() and len(text) < 40):
            marked.append(f"## {text}")
        elif bold:
            marked.append(f"**{text}**")
        else:
            marked.append(text)
    return {"text": plain, "marked": "\n".join(marked), "links": links, "pages": len(doc)}


# ---------------- LaTeX ----------------

PREAMBLE = r"""%-------------------------
% Converted from PDF by JobPilot. Template: Jake Gutierrez's resume (MIT).
%-------------------------
\documentclass[letterpaper,11pt]{article}
\usepackage[empty]{fullpage}
\usepackage{titlesec}
\usepackage[usenames,dvipsnames]{color}
\usepackage{enumitem}
\usepackage[hidelinks]{hyperref}
\usepackage[english]{babel}
\usepackage{tabularx}
\input{glyphtounicode}
\pagestyle{empty}
\addtolength{\oddsidemargin}{-0.5in}
\addtolength{\evensidemargin}{-0.5in}
\addtolength{\textwidth}{1in}
\addtolength{\topmargin}{-.5in}
\addtolength{\textheight}{1.0in}
\urlstyle{same}
\raggedbottom
\raggedright
\setlength{\tabcolsep}{0in}
\titleformat{\section}{\vspace{-4pt}\scshape\raggedright\large}{}{0em}{}[\color{black}\titlerule \vspace{-5pt}]
\pdfgentounicode=1

\newcommand{\resumeItem}[1]{\item\small{{#1 \vspace{-2pt}}}}
\newcommand{\resumeSubheading}[4]{
  \vspace{-2pt}\item
    \begin{tabular*}{0.97\textwidth}[t]{l@{\extracolsep{\fill}}r}
      \textbf{#1} & #2 \\
      \textit{\small#3} & \textit{\small #4} \\
    \end{tabular*}\vspace{-7pt}
}
\newcommand{\resumeProjectHeading}[2]{
  \item
  \begin{tabular*}{0.97\textwidth}{l@{\extracolsep{\fill}}r}
    \small#1 & #2 \\
  \end{tabular*}\vspace{-7pt}
}
\renewcommand\labelitemii{$\vcenter{\hbox{\tiny$\bullet$}}$}
\newcommand{\resumeSubHeadingListStart}{\begin{itemize}[leftmargin=0.15in, label={}]}
\newcommand{\resumeSubHeadingListEnd}{\end{itemize}}
\newcommand{\resumeItemListStart}{\begin{itemize}}
\newcommand{\resumeItemListEnd}{\end{itemize}\vspace{-5pt}}
"""


def _e(text: str) -> str:
    return escape_latex(re.sub(r"\s+", " ", text or "").strip())


def _url(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    if not re.match(r"^(https?://|mailto:|tel:)", url, re.I) or re.search(r"[\s{}\\]", url):
        return None
    return url.replace("%", r"\%").replace("#", r"\#")


def _guess_url(text: str) -> str | None:
    t = text.strip()
    if re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", t):
        return "mailto:" + t
    if re.match(r"^(https?://)?(www\.)?(linkedin\.com|github\.com|gitlab\.com|kaggle\.com|leetcode\.com)/", t, re.I) \
            or re.match(r"^https?://", t):
        return t if t.startswith("http") else "https://" + t
    return None


def render_jake(r: ImportedResume) -> str:
    out = [PREAMBLE, r"\begin{document}", "", r"\begin{center}",
           rf"    \textbf{{\Huge \scshape {_e(r.name) or 'Your Name'}}} \\ \vspace{{1pt}}"]
    parts = []
    for c in r.contact:
        if not c.text.strip():
            continue
        url = _url(c.url) or _url(_guess_url(c.text))
        parts.append(rf"\href{{{url}}}{{\underline{{{_e(c.text)}}}}}" if url else _e(c.text))
    if parts:
        out.append(r"    \small " + " $|$\n    ".join(parts))
    out += [r"\end{center}", ""]

    for sec in r.sections:
        title = _e(sec.title) or "Section"
        body: list[str] = []
        if sec.kind in ("summary", "text"):
            if sec.text.strip():
                body.append(_e(sec.text))
        elif sec.kind == "skills":
            rows = [s for s in sec.skills if s.items.strip()]
            if rows:
                body += [r" \begin{itemize}[leftmargin=0.15in, label={}]", r"    \small{\item{"]
                body.append(" \\\\\n".join(
                    (rf"     \textbf{{{_e(s.label)}}}{{: {_e(s.items)}}}" if s.label.strip() else rf"     {_e(s.items)}")
                    for s in rows))
                body += [r"    }}", r" \end{itemize}"]
        elif sec.kind == "list":
            items = [i for i in sec.items if i.strip()]
            if items:
                body.append(r"  \resumeSubHeadingListStart")
                body.append(r"    \item \resumeItemListStart")
                body += [rf"      \resumeItem{{{_e(i)}}}" for i in items]
                body.append(r"    \resumeItemListEnd")
                body.append(r"  \resumeSubHeadingListEnd")
        else:  # entries
            ents = [en for en in sec.entries if en.title.strip() or en.bullets]
            if ents:
                body.append(r"  \resumeSubHeadingListStart")
                for en in ents:
                    if en.stack.strip() or not (en.subtitle.strip() or en.location.strip()):
                        head = rf"\textbf{{{_e(en.title)}}}"
                        extra = " $|$ ".join(x for x in [_e(en.subtitle), _e(en.stack)] if x)
                        if extra:
                            head += rf" $|$ \emph{{{extra}}}"
                        body.append(rf"    \resumeProjectHeading{{{head}}}{{{_e(en.dates)}}}")
                    else:
                        body.append(rf"    \resumeSubheading{{{_e(en.title)}}}{{{_e(en.dates)}}}"
                                    rf"{{{_e(en.subtitle)}}}{{{_e(en.location)}}}")
                    bullets = [b for b in en.bullets if b.strip()]
                    if bullets:
                        body.append(r"      \resumeItemListStart")
                        body += [rf"        \resumeItem{{{_e(b)}}}" for b in bullets]
                        body.append(r"      \resumeItemListEnd")
                body.append(r"  \resumeSubHeadingListEnd")
        if body:
            out += [rf"\section{{{title}}}", *body, ""]
    out.append(r"\end{document}")
    return "\n".join(out) + "\n"


# ---------------- did anything get lost or made up? ----------------

def resume_text(r: ImportedResume) -> str:
    parts = [r.name, *[c.text for c in r.contact]]
    for s in r.sections:
        parts += [s.title, s.text, *s.items, *[f"{k.label} {k.items}" for k in s.skills]]
        for e in s.entries:
            parts += [e.title, e.subtitle, e.dates, e.location, e.stack, *e.bullets]
    return "\n".join(p for p in parts if p)


def _norm(t: str) -> str:
    t = t.replace("–", "-").replace("—", "-").replace("ﬁ", "fi").replace("ﬂ", "fl")
    return re.sub(r"-\s*\n\s*", "", t).lower()


def fidelity(r: ImportedResume, pdf_text: str) -> dict:
    """{"coverage": 0-100 share of the PDF's words kept, "new_numbers": [...], "missing": [sample words]}"""
    src, out = _norm(pdf_text), _norm(resume_text(r))
    words = lambda t: re.findall(r"[a-z][a-z0-9+#.]{3,}", t)
    src_words = Counter(words(src))
    out_words = set(words(out))
    total = sum(src_words.values()) or 1
    kept = sum(c for w, c in src_words.items() if w in out_words or w.rstrip(".") in out_words)
    missing = [w for w, _ in src_words.most_common() if w not in out_words and w.rstrip(".") not in out_words][:12]
    nums = lambda t: set(re.findall(r"\d+(?:[.,]\d+)?", t))
    new_numbers = sorted(nums(out) - nums(src))
    return {"coverage": round(100 * kept / total), "new_numbers": new_numbers, "missing": missing}
