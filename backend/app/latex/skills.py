"""Add skills the user CONFIRMED they have to the resume's Skills section.

Bullets and the summary are rewritten by the model; the Skills section is not. It is only
ever appended to, mechanically, with skills the user ticked as "I really have this". The
model may suggest which category a skill belongs in, nothing more.

Supported layouts (each line becomes a SkillLine with an insertion point at the end of its list):
    \\textbf{Languages}{: Python, SQL}          Jake's Resume
    \\textbf{Languages:} Python, SQL \\\\          label then text, up to \\\\ or the next line
    \\textbf{Languages}: Python, SQL
    \\cvskill{Languages}{Python, SQL}           Awesome-CV
    \\item Python, SQL, Docker                  unlabelled list items
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from ..ats.synonyms import variants
from .extract import _sections, match_brace, strip_comments, to_plain


@dataclass
class SkillLine:
    label: str          # "Languages" ("" when the line has no label)
    insert_at: int      # offset in the .tex where ", New Skill" goes
    text: str           # plain text of the list, e.g. "Python, SQL, Java"

    def to_dict(self) -> dict:
        return asdict(self)


def _section_span(clean: str) -> tuple[int, int] | None:
    secs = _sections(clean)
    for i, (pos, title) in enumerate(secs):
        if "skill" in title.lower() or title.lower() in ("technologies", "tech stack", "technical proficiencies"):
            start = match_brace(clean, clean.index("{", pos)) + 1
            end = secs[i + 1][0] if i + 1 < len(secs) else clean.find("\\end{document}")
            return start, (end if end > 0 else len(clean))
    return None


def _trim_end(clean: str, lo: int, hi: int) -> int:
    """Move hi left past whitespace, a trailing period and \\\\ line breaks, so ', X' lands after the last item."""
    while True:
        while hi > lo and clean[hi - 1].isspace():
            hi -= 1
        if clean[lo:hi].endswith("\\\\"):
            hi -= 2
            continue
        if hi > lo and clean[hi - 1] in ".;" and not clean[lo:hi].endswith("\\."):
            hi -= 1
            continue
        return hi


def _line_end(clean: str, start: int, stop: int) -> int:
    """End of a 'Label: items' run: the next \\\\, \\item, \\textbf, blank line or unbalanced '}'."""
    depth, i = 0, start
    while i < stop:
        c = clean[i]
        if c == "\\":
            if clean.startswith("\\\\", i) and depth == 0:
                return i
            if depth == 0 and re.match(r"\\(item|textbf|cvskill|end|begin)\b", clean[i:]):
                return i
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return i
        elif c == "\n" and depth == 0 and clean[i + 1:i + 2] == "\n":
            return i
        i += 1
    return stop


def find_skill_lines(tex: str) -> list[SkillLine]:
    clean = strip_comments(tex)
    span = _section_span(clean)
    if not span:
        return []
    lo, hi = span
    lines: list[SkillLine] = []

    for m in re.finditer(r"\\(textbf|cvskill)\s*\{", clean[lo:hi]):
        b = lo + m.end() - 1
        close = match_brace(clean, b)
        label = to_plain(clean[b + 1:close]).strip().rstrip(":").strip()
        j = close + 1
        while j < hi and clean[j] in " \t":
            j += 1
        if j < hi and clean[j] == "{":                       # \textbf{L}{: items} or \cvskill{L}{items}
            c2 = match_brace(clean, j)
            body_lo, body_hi = j + 1, c2
        else:                                                # \textbf{L:} items \\  or  \textbf{L}: items
            body_lo = j
            body_hi = _line_end(clean, j, hi)
        text = to_plain(clean[body_lo:body_hi]).strip().lstrip(":").strip()
        if not label or not text:
            continue
        lines.append(SkillLine(label, _trim_end(clean, body_lo, body_hi), text))

    if not lines:  # unlabelled: \item a, b, c
        for m in re.finditer(r"\\item\b(\[[^\]]*\])?", clean[lo:hi]):
            s = lo + m.end()
            e = _line_end(clean, s, hi)
            text = to_plain(clean[s:e]).strip()
            if "," in text:
                lines.append(SkillLine("", _trim_end(clean, s, e), text))
    return lines


# ---------- which line does a skill belong on ----------

GROUPS = {
    "language": {"python", "java", "c", "c++", "c#", "javascript", "typescript", "go", "golang", "rust", "kotlin",
                 "swift", "r", "scala", "bash", "shell", "html", "css", "php", "ruby", "matlab", "dart", "sql",
                 "perl", "haskell", "julia", "solidity", "verilog", "vhdl"},
    "ml": {"pytorch", "tensorflow", "keras", "scikit-learn", "sklearn", "hugging face", "transformers", "opencv",
           "langchain", "langgraph", "llamaindex", "xgboost", "lightgbm", "jax", "onnx", "mlflow", "rag", "llm",
           "nlp", "computer vision", "deep learning", "machine learning", "peft", "lora", "spacy", "nltk",
           "yolo", "cuda", "openai api", "vllm", "kubeflow", "statistics"},
    "data": {"pandas", "numpy", "spark", "pyspark", "hadoop", "kafka", "airflow", "dbt", "tableau", "power bi",
             "excel", "postgresql", "mysql", "mongodb", "redis", "sqlite", "snowflake", "bigquery", "elasticsearch",
             "matplotlib", "seaborn", "plotly", "databricks", "cassandra", "dynamodb", "etl"},
    "web": {"react", "node.js", "nodejs", "express", "django", "flask", "fastapi", "spring", "spring boot",
            "next.js", "angular", "vue", "graphql", "rest api", "tailwind", "redux", "flutter", "react native"},
    "tools": {"docker", "kubernetes", "aws", "gcp", "azure", "git", "github actions", "linux", "jenkins",
              "terraform", "ci/cd", "jira", "postman", "nginx", "ansible", "vercel", "firebase", "figma"},
}
LABEL_GROUP = [("language", r"language"), ("ml", r"machine|\bml\b|\bai\b|deep|nlp|vision|data science|model"),
               ("data", r"data|database|analytic|\bdb\b"), ("web", r"framework|web|backend|frontend|librar"),
               ("tools", r"tool|devops|cloud|engineering|platform|other|technolog|developer|infra")]


def _group(skill: str) -> str | None:
    s = skill.lower().strip()
    for g, names in GROUPS.items():
        if s in names:
            return g
    return None


def _label_group(label: str) -> str | None:
    for g, pat in LABEL_GROUP:
        if re.search(pat, label.lower()):
            return g
    return None


def choose_line(skill: str, lines: list[SkillLine], hint: str | None = None) -> SkillLine | None:
    if not lines:
        return None
    if hint:
        for ln in lines:
            if ln.label.lower() == hint.lower().strip():
                return ln
    g = _group(skill)
    if g:
        for ln in lines:
            if _label_group(ln.label) == g:
                return ln
        # libraries without an ML/data line usually sit with frameworks/tools
        fallback = {"ml": ("web", "tools"), "data": ("tools", "web"), "web": ("tools",), "tools": ("web",)}
        for alt in fallback.get(g, ()):
            for ln in lines:
                if _label_group(ln.label) == alt:
                    return ln
    for ln in lines:
        if _label_group(ln.label) == "tools":
            return ln
    return lines[-1]


def already_listed(skill: str, lines: list[SkillLine]) -> bool:
    hay = " , ".join(ln.text.lower() for ln in lines)
    return any(re.search(r"(?<![a-z0-9+#])" + re.escape(v.lower()) + r"(?![a-z0-9+#])", hay)
               for v in variants(skill, []))


def skill_inserts(tex: str, placements: dict[str, str]) -> list[tuple[int, str]]:
    """(offset, escaped LaTeX) for each {skill: line label}. Unknown labels fall back to choose_line."""
    from .apply import escape_latex
    lines = find_skill_lines(tex)
    out = []
    for skill, label in placements.items():
        if already_listed(skill, lines):
            continue
        ln = choose_line(skill, lines, label)
        if ln is None:
            raise ValueError("No Skills section lines found to add skills to.")
        sep = ", " if ln.text.strip() else ""
        out.append((ln.insert_at, sep + escape_latex(skill.strip())))
    return out
