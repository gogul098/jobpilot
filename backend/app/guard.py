"""Reject revisions that invent facts. The resume can be reworded, never embellished."""
from __future__ import annotations

import re

from .ats.synonyms import variants
from .schemas import JDProfile, Revision

_NUM = re.compile(r"\d+(?:[.,]\d+)?")
# Tech-looking tokens: CamelCase, ALLCAPS, or containing digits/+/# (PyTorch, AWS, YOLO11, C++)
_TECH = re.compile(r"\b(?:[A-Z][a-z]+[A-Z]\w*|[A-Z]{2,}\w*|\w*\d\w*|\w+[+#]+)")


def _in(term: str, hay: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])", hay) is not None


def check_revision(rev: Revision, original: str, resume_text: str, jd: JDProfile,
                   confirmed: list[str] | tuple = (), kind: str = "bullet") -> str | None:
    """Return a rejection reason, or None if the revision is safe to show.

    `confirmed` are skills the user ticked as "I really have this"; they count as part of the resume.
    """
    new = rev.new_text.strip()
    if not new:
        return "empty text"
    if "\\" in new or re.search(r"\$.*\$", new):
        return "contains LaTeX markup"
    limit = max(450, int(len(original) * 1.6)) if kind == "summary" else max(60, int(len(original) * 1.35))
    if len(new) > limit:
        return "much longer than the original"
    extra = []
    for c in confirmed:
        extra += variants(c, [])
    hay = (resume_text + "\n" + "\n".join(extra)).lower()
    nums = set(_NUM.findall(resume_text))
    for n in _NUM.findall(new):
        if n not in nums:
            return f"adds a number not in your resume ({n})"
    for s in jd.hard_skills:
        vs = variants(s.name, s.aliases)
        if any(_in(v, new.lower()) for v in vs) and not any(_in(v, hay) for v in vs):
            return f"claims a skill your resume does not show ({s.name})"
    for tok in _TECH.findall(new):
        if not _in(tok, hay):
            return f"adds a term not in your resume ({tok})"
    return None


# ---------- style: real rewrites, not keyword stuffing ----------

_TAIL_LIST = re.compile(r"\b(?:using|with|via|leveraging|utilizing|including|such as|through|in)\s+([^.;]+)$", re.I)


def job_terms(jd: JDProfile) -> list[tuple[str, list[str]]]:
    terms = [(s.name, variants(s.name, s.aliases)) for s in jd.hard_skills]
    have = {t.lower() for t, _ in terms}
    terms += [(k, variants(k, [])) for k in jd.keywords if k.lower() not in have]
    return terms


def added_terms(original: str, new: str, jd: JDProfile) -> list[str]:
    """Job skills/keywords the new text shows that the original block didn't."""
    o, n = original.lower(), new.lower()
    return [t for t, vs in job_terms(jd) if any(_in(v, n) for v in vs) and not any(_in(v, o) for v in vs)]


def check_style(new: str, original: str, added: list[str], kind: str = "bullet") -> str | None:
    """Reject the lazy patterns: keywords tacked on the end, keyword lists, too many terms in one line."""
    norm = lambda t: re.sub(r"[\s.;,]+$", "", re.sub(r"\s+", " ", t)).lower()
    o, n = norm(original), norm(new)
    if added and n.startswith(o) and len(n) > len(o) + 2:
        return "only tacks job keywords onto the end; the line itself isn't improved"
    limit = 4 if kind == "summary" else 2
    if len(added) > limit:
        return f"packs {len(added)} job keywords into one {'summary' if kind == 'summary' else 'bullet'} (keyword stuffing)"
    m = _TAIL_LIST.search(n)
    if m and kind != "summary":
        items = [x for x in re.split(r",|\band\b", m.group(1)) if x.strip()]
        if len(items) >= 3 and sum(any(_in(a.lower(), x) for a in added) for x in items) >= 2:
            return "ends with a list of keywords instead of saying what they were used for"
    return None


def check_context(added: list[str], original: str, context: str, jd: JDProfile,
                  confirmed: list[str] | tuple = ()) -> str | None:
    """A tool may be worked into a bullet only if that project's heading (its stack) or the bullet lists it.

    Skills the user confirmed aren't on the resume at all, so there's no stack to check; those are
    capped to one bullet in pipeline._suggest instead.
    """
    if not context.strip():
        return None
    tools = {s.name: variants(s.name, s.aliases) for s in jd.hard_skills}
    hay = (context + "\n" + original).lower()
    conf = {c.lower() for c in confirmed}
    for t in added:
        if t in tools and t.lower() not in conf and not any(_in(v, hay) for v in tools[t]):
            project = context.split(" | ")[0]
            return f"says {project} used {t}, but that project's stack doesn't list it"
    return None
