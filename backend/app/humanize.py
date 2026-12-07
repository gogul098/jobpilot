"""Make rewritten resume text read like a person wrote it.

Two layers:
1. `clean()`: deterministic. Swaps the stock phrases language models overuse ("leveraged",
   "spearheaded", "seamlessly", em dashes ...) for plain wording. Never touches numbers, tools
   or skills, so it can't break the fact check.
2. The `humanize` LLM task (context/humanize.md), run in pipeline._suggest: rewrites the drafts
   in the candidate's own voice, using their original bullets as the style sample. Its output
   is fact-checked again and dropped if it loses a fact or a job keyword.

`tells()` lists what still sounds machine-written, for the UI. No tool can promise a given AI
detector's verdict (they disagree with each other and flag human text too); the aim is wording
that sounds like the candidate.
"""
from __future__ import annotations

import re

# (pattern, replacement). Replacement "" deletes. Applied case-insensitively; the first letter's case is kept.
_SWAPS: list[tuple[str, str]] = [
    (r"\bin order to\b", "to"),
    (r"\bleveraging\b", "using"), (r"\bleveraged\b", "used"), (r"\bleverages\b", "uses"), (r"\bleverage\b", "use"),
    (r"\butilizing\b", "using"), (r"\butilized\b", "used"), (r"\butilizes\b", "uses"), (r"\butilize\b", "use"),
    (r"\butilization\b", "use"),
    (r"\bharnessing\b", "using"), (r"\bharnessed\b", "used"), (r"\bharness\b", "use"),
    (r"\bspearheaded\b", "led"), (r"\bspearheading\b", "leading"),
    (r"\bfacilitated\b", "enabled"), (r"\bfacilitating\b", "enabling"),
    (r"\bshowcasing\b", "showing"), (r"\bshowcased\b", "showed"),
    (r"\bfostering\b", "building"), (r"\bfostered\b", "built"),
    (r"\bdelved into\b", "studied"), (r"\bdelving into\b", "studying"),
    (r"\bembarked on\b", "started"),
    (r"\bempowered\b", "helped"), (r"\bempowering\b", "helping"),
    (r"\ba (?:wide|broad|diverse) (?:range|array|variety) of\b", "many"),
    (r"\ba plethora of\b", "many"), (r"\bmyriad\b", "many"),
    (r"\bcutting-edge\b", "modern"), (r"\bstate-of-the-art\b(?= (?:tools|technolog))", "modern"),
    (r"\bseamless(?:ly)?\s*", ""), (r"\bsuccessfully\s+", ""), (r"\beffectively\s+", ""),
    (r"\bmeticulously\s+", ""), (r"\bdiligently\s+", ""), (r"\bactively\s+", ""), (r"\bstrategically\s+", ""),
    (r"\bpassionate about\b", "interested in"), (r"\bhighly motivated\s+", ""), (r"\bresults-driven\s+", ""),
    (r"\bdetail-oriented\s+", ""), (r"\bdynamic\s+", ""), (r"\bproven track record of\b", "a record of"),
    (r"\bplayed a (?:key|pivotal|crucial) role in\b", "helped with"),
    (r"\b(?:pivotal|crucial)\b", "key"),
    (r"^(?:Furthermore|Moreover|Additionally),?\s+", ""),
]
_LEAD = {"used": "Applied", "uses": "Applies", "enabled": "Enabled"}   # bullets should still open with a verb

TELLS = re.compile(r"\b(?:leverag\w*|utiliz\w*|spearhead\w*|seamless\w*|robust|cutting-edge|synerg\w*|delve\w*|"
                   r"tapestry|pivotal|showcas\w*|foster\w*|holistic|paradigm|empower\w*|innovative|passionate|"
                   r"dynamic|meticulous\w*|furthermore|moreover|ensuring|streamlining|unlock\w*|elevat\w*|"
                   r"navigat\w* the|in today's|ever-evolving|game-chang\w*|transformative)\b", re.I)


def _keep_case(src: str, rep: str) -> str:
    return rep[:1].upper() + rep[1:] if src[:1].isupper() and rep else rep


def clean(text: str) -> tuple[str, int]:
    """Plainer wording. Returns (text, number of changes)."""
    n = 0
    out = text
    out, k = re.subn(r"\s*[—–]\s*|\s+--?\s+", ", ", out)       # em/en dashes used as pauses
    n += k
    for pat, rep in _SWAPS:
        out, k = re.subn(pat, lambda m: _keep_case(m.group(0), rep), out, flags=re.I | re.M)
        n += k
    first = out.split(" ", 1)
    if first and first[0].lower() in _LEAD:
        out = _LEAD[first[0].lower()] + (" " + first[1] if len(first) > 1 else "")
    out = re.sub(r"\s+([,.;:])", r"\1", out)
    out = re.sub(r",\s*,", ",", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    if out and out[0].islower():
        out = out[0].upper() + out[1:]
    return out, n


def tells(text: str) -> list[str]:
    """Phrases and patterns that make text read machine-written."""
    found = sorted({m.group(0).lower() for m in TELLS.finditer(text)})
    if re.search(r"\bnot only\b.*\bbut also\b", text, re.I):
        found.append("not only ... but also")
    if "—" in text:
        found.append("em dash")
    return found


def repeated_openers(texts: list[str]) -> list[str]:
    """Opening verbs used by more than two bullets (reads templated)."""
    counts: dict[str, int] = {}
    for t in texts:
        w = (t.split() or [""])[0].lower().strip(",.")
        if w:
            counts[w] = counts.get(w, 0) + 1
    return sorted(w for w, c in counts.items() if c > 2)
