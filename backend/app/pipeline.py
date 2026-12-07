"""The jobs the worker runs.

analyze: JD -> JSON, LaTeX -> blocks, compile + score, then suggest revisions.
suggest: (re)generate revisions, optionally with skills the user confirmed they have.
apply:   paste accepted text into the LaTeX, compile, re-score.
recommend: resume only -> target roles -> job search -> jobs ranked by fit.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Awaitable, Callable

from .ats import score as ats
from . import humanize
from .config import settings
from .guard import added_terms, check_context, check_revision, check_style
from .latex.apply import apply_revisions
from .latex.skills import already_listed, choose_line, find_skill_lines, skill_inserts
from .latex.compile import compile_pdf
from .latex.extract import Block, extract_blocks
from .llm.router import ModelRouter
from .schemas import EmailDraft, HumanizedSet, ImportedResume, JDProfile, ResumeProfile, Revision, RevisionSet
from . import jobs_search, storage

Progress = Callable[[str, str], Awaitable[None]]


class PipelineError(RuntimeError):
    pass


async def _compile(tex: str) -> bytes:
    res = await asyncio.to_thread(compile_pdf, tex)
    if not res.ok:
        raise PipelineError("LaTeX did not compile:\n" + res.log)
    return res.pdf


def _bullets(blocks: list[Block], edits: dict[str, str] | None = None) -> list[str]:
    edits = edits or {}
    return [edits.get(b.id, b.text) for b in blocks if b.kind == "bullet"]


async def import_pdf(router: ModelRouter, user: str, job_id: str, progress: Progress) -> str:
    """PDF upload -> LaTeX (Jake's template), saved as original.tex. Returns the .tex."""
    from . import pdf_import
    await progress("import", "Reading your PDF")
    try:
        pdf = pdf_import.read_pdf(storage.read(user, job_id, "source.pdf"))
    except ValueError as e:
        raise PipelineError(str(e))
    await progress("import", "Turning your PDF into editable LaTeX")
    resume, model = await router.complete_json(
        "pdf_to_resume", {"marked_text": pdf["marked"][:25000], "links": pdf["links"][:20]}, ImportedResume)
    if not resume.sections:
        raise PipelineError("Couldn't find any resume sections in that PDF. Try uploading the .tex instead.")
    tex = pdf_import.render_jake(resume)
    check = pdf_import.fidelity(resume, pdf["text"])
    res = await asyncio.to_thread(compile_pdf, tex)
    if not res.ok:   # every string is escaped, so this means a bug; say so plainly
        raise PipelineError("The converted LaTeX didn't compile:\n" + res.log)
    storage.write(user, job_id, "original.tex", tex)
    storage.write(user, job_id, "import.json", {**check, "pages": pdf["pages"], "model": model,
                                                "sections": [s.title for s in resume.sections]})
    return tex


async def analyze(router: ModelRouter, user: str, job_id: str, jd_text: str, progress: Progress) -> dict:
    raw = storage.read(user, job_id, "original.tex")
    tex = raw.decode("utf-8") if raw is not None else await import_pdf(router, user, job_id, progress)

    await progress("jd", "Reading the job description")
    jd, jd_model = await router.complete_json("jd_extract", {"jd_text": jd_text[:20000]}, JDProfile)

    await progress("parse", "Finding the editable text in your LaTeX")
    blocks = extract_blocks(tex)
    if not blocks:
        raise PipelineError("No bullets or summary found. Supported: \\item, \\resumeItem{...}, \\cvitem{...}.")

    await progress("compile", "Compiling your current resume")
    res = await asyncio.to_thread(compile_pdf, tex)
    repairs: list[str] = []
    if not res.ok:
        from .latex.repair import candidates
        for fixed, desc in candidates(tex):
            r2 = await asyncio.to_thread(compile_pdf, fixed)
            if r2.ok:
                await progress("compile", "Fixed a template problem so your resume compiles")
                tex, res, repairs = fixed, r2, desc
                storage.write(user, job_id, "original.tex", tex)
                blocks = extract_blocks(tex)
                break
    if not res.ok:
        raise PipelineError("Your .tex file doesn't compile on the server (pdflatex, TeX Live 2024), before any "
                            "changes were made:\n" + res.log + "\nIt may compile on Overleaf because Overleaf uses "
                            "a different TeX Live version. Recompile on Overleaf with TeX Live 2024 to see the same error.")
    pdf = res.pdf
    storage.write(user, job_id, "original.pdf", pdf)

    await progress("score", "Scoring your current resume")
    before = ats.score(jd, pdf, _bullets(blocks))
    analysis = {"jd": jd.model_dump(), "blocks": [b.to_dict() for b in blocks],
                "pdf_text": ats.pdf_facts(pdf)["text"], "score_before": before.to_dict(),
                "confirmed_skills": [], "models": {"jd": jd_model}, "repairs": repairs,
                "imported": storage.read_json(user, job_id, "import.json")}
    storage.write(user, job_id, "analysis.json", analysis)
    return await _suggest(router, user, job_id, analysis, [], progress)


async def suggest(router: ModelRouter, user: str, job_id: str, confirmed: list[str], progress: Progress) -> dict:
    analysis = storage.read_json(user, job_id, "analysis.json")
    if not analysis:
        raise PipelineError("Run the analysis first.")
    return await _suggest(router, user, job_id, analysis, confirmed, progress)


async def _suggest(router: ModelRouter, user: str, job_id: str, analysis: dict,
                   confirmed: list[str], progress: Progress) -> dict:
    jd = JDProfile(**analysis["jd"])
    blocks = [Block(**b) for b in analysis["blocks"]]
    before = analysis["score_before"]
    confirmed = [c for c in confirmed if c in before["missing"]]
    still_missing = [m for m in before["missing"] if m not in confirmed]
    tex = storage.read(user, job_id, "original.tex").decode("utf-8")
    skill_lines = find_skill_lines(tex)

    await progress("revise", "Writing revisions for this job"
                   + (f" (using {len(confirmed)} confirmed skill(s))" if confirmed else ""))
    payload = {"job": jd.model_dump(exclude_none=True),
               "blocks": [{"id": b.id, "kind": b.kind, "section": b.section, "context": b.context,
                           "text": b.text} for b in blocks],
               "skills_not_shown": before["weak_placement"],
               "confirmed_skills": confirmed,
               "missing_skills": still_missing,
               "skill_lines": [ln.label for ln in skill_lines if ln.label]}
    revs, rev_model = await router.complete_json("revise", payload, RevisionSet)

    await progress("guard", "Fact-checking every revision and blocking keyword stuffing")
    by_id = {b.id: b for b in blocks}
    resume_text = "\n".join(b.text for b in blocks) + "\n" + analysis["pdf_text"]

    def vet(bid: str, text: str):
        """Humanizer clean-up, then the fact check and the style check. -> (text, reason, added, n_fixed)"""
        b = by_id[bid]
        txt, fixed = humanize.clean(text)
        why = check_revision(Revision(id=bid, new_text=txt, reason=""), b.text, resume_text, jd, confirmed, b.kind)
        added = added_terms(b.text, txt, jd)
        why = why or check_style(txt, b.text, added, b.kind)
        if b.kind == "bullet":
            why = why or check_context(added, b.text, b.context, jd, confirmed)
        return txt, why, added, fixed

    drafts: dict[str, dict] = {}
    rejected: list[dict] = []
    hum = {"enabled": settings.humanize, "llm": False, "rewritten": 0, "phrases_fixed": 0}
    for r in revs.revisions:
        b = by_id.get(r.id)
        if not b or r.id in drafts or r.new_text.strip() == b.text:
            continue
        txt, why, added, fixed = vet(r.id, r.new_text.strip())
        item = {"id": r.id, "section": b.section, "context": b.context, "kind": b.kind, "old": b.text,
                "new": txt, "reason": r.reason, "keywords_added": added}
        if why:
            rejected.append({**item, "new": r.new_text.strip(), "rejected_because": why})
            continue
        drafts[r.id] = item
        hum["phrases_fixed"] += fixed

    # Humanizer, second layer: reword the survivors in the candidate's own voice, then re-check.
    if settings.humanize and drafts:
        await progress("humanize", "Humanizer: rewording the changes in your own voice")
        voice = [b.text for b in blocks if b.kind == "bullet"][:6]
        items = [{"id": i, "kind": d["kind"], "draft": d["new"], "keep": d["keywords_added"]} for i, d in drafts.items()]
        try:
            hs, _ = await router.complete_json("humanize", {"voice": voice, "items": items}, HumanizedSet)
            hum["llm"] = True
            for h in hs.items:
                d = drafts.get(h.id)
                if not d or not h.text.strip() or h.text.strip() == d["new"]:
                    continue
                txt, why, added, fixed = vet(h.id, h.text.strip())
                if why or not set(d["keywords_added"]) <= set(added):
                    continue          # the humanized line lost a fact or a keyword: keep the draft
                d["new"], d["keywords_added"] = txt, added
                hum["rewritten"] += 1
                hum["phrases_fixed"] += fixed
        except Exception as e:  # busy models or bad output: the drafts are still good
            logging.warning("humanize pass skipped: %s", e)
            hum["skipped"] = "The humanizer model was busy, so only the phrase clean-up ran."

    await progress("guard", "Measuring what each change gains")
    base = ats.text_points(jd, resume_text, _bullets(blocks))
    scored = []
    for d in drafts.values():
        gain = ats.text_points(jd, resume_text + "\n" + d["new"], _bullets(blocks, {d["id"]: d["new"]})) - base
        scored.append({**d, "gain": round(gain, 1), "tells": humanize.tells(d["new"])})
    scored.sort(key=lambda s: -s["gain"])

    # The same keyword in every bullet reads as stuffing: each term goes into at most two bullets.
    uses: dict[str, int] = {}
    suggestions = []
    for sg in scored:
        cap = lambda t: 1 if t in confirmed else 2     # confirmed skills: one bullet, plus the Skills section
        over = [t for t in sg["keywords_added"] if uses.get(t, 0) >= cap(t)] if sg["kind"] != "summary" else []
        if over:
            n = cap(over[0])
            rejected.append({**sg, "rejected_because": f"{over[0]} is already worked into {n} other bullet{'s' if n > 1 else ''}"})
            continue
        if sg["kind"] != "summary":
            for t in sg["keywords_added"]:
                uses[t] = uses.get(t, 0) + 1
        suggestions.append(sg)

    # Confirmed skills always go into the Skills section (that's where an ATS and a recruiter look first).
    hints = {p.skill.lower(): p.category for p in revs.skill_placements}
    skill_adds, advice = [], list(revs.general_advice)
    for sk in confirmed:
        if already_listed(sk, skill_lines):
            continue
        ln = choose_line(sk, skill_lines, hints.get(sk.lower()))
        if ln is None:
            advice.insert(0, f"Add {sk} to your Skills section: JobPilot couldn't find a skills list it can edit.")
            continue
        gain = ats.text_points(jd, resume_text + "\n" + sk, _bullets(blocks)) - base
        skill_adds.append({"id": f"skill:{sk}", "skill": sk, "category": ln.label, "line": ln.text,
                           "gain": round(gain, 1)})

    accepted = {s["id"]: s["new"] for s in suggestions}
    combined = round(ats.text_points(jd, resume_text + "\n" + "\n".join(accepted.values())
                                     + "\n" + "\n".join(a["skill"] for a in skill_adds),
                                     _bullets(blocks, accepted)) - base, 1)

    analysis.update({"suggestions": suggestions, "rejected": rejected, "confirmed_skills": confirmed,
                     "missing_skills": still_missing, "advice": advice, "projected_gain": combined,
                     "skill_adds": skill_adds, "skill_categories": [ln.label for ln in skill_lines],
                     "humanizer": {**hum, "repeated_openers": humanize.repeated_openers([s["new"] for s in suggestions
                                                                                          if s["kind"] == "bullet"])}})
    analysis["models"]["revise"] = rev_model
    storage.write(user, job_id, "analysis.json", analysis)
    return {"stage": "analyzed", "suggestions": len(suggestions), "score_before": before["total"],
            "projected_gain": combined}


async def apply(user: str, job_id: str, edits: dict[str, str], progress: Progress) -> dict:
    analysis = storage.read_json(user, job_id, "analysis.json")
    if not analysis:
        raise PipelineError("Run the analysis first.")
    tex = storage.read(user, job_id, "original.tex").decode("utf-8")
    blocks = [Block(**b) for b in analysis["blocks"]]

    def build(chosen: dict[str, str]) -> str:
        """Block edits are {block id: text}; skill additions are {"skill:Docker": "Tools"}."""
        texts = {k: v for k, v in chosen.items() if not k.startswith("skill:")}
        skills = {k[6:]: v for k, v in chosen.items() if k.startswith("skill:")}
        try:
            ins = skill_inserts(tex, skills) if skills else []
        except ValueError as e:
            raise PipelineError(str(e))
        return apply_revisions(tex, blocks, texts, inserts=ins)

    await progress("apply", "Pasting your accepted changes into the LaTeX")
    new_tex = build(edits)
    storage.write(user, job_id, "revised.tex", new_tex)

    await progress("compile", "Compiling the revised PDF")
    skipped: dict[str, str] = {}
    res = await asyncio.to_thread(compile_pdf, new_tex)
    if not res.ok:
        # The original compiled during analysis, so one or more edits broke it.
        # Find them one at a time, drop them, and build the PDF from the rest.
        await progress("compile", "One change broke the LaTeX; finding and skipping it")
        for bid, text in edits.items():
            one = await asyncio.to_thread(compile_pdf, build({bid: text}))
            if not one.ok:
                skipped[bid] = one.log.splitlines()[0] if one.log else "compile error"
        edits = {k: v for k, v in edits.items() if k not in skipped}
        new_tex = build(edits) if edits else tex
        res = await asyncio.to_thread(compile_pdf, new_tex)
        if not res.ok:
            raise PipelineError("LaTeX did not compile after your changes:\n" + res.log)
        storage.write(user, job_id, "revised.tex", new_tex)
    pdf = res.pdf
    storage.write(user, job_id, "revised.pdf", pdf)

    await progress("score", "Re-scoring")
    after = ats.score(JDProfile(**analysis["jd"]), pdf,
                      _bullets(blocks, {k: v for k, v in edits.items() if not k.startswith("skill:")}))
    result = {"score_before": analysis["score_before"]["total"], "score_after": after.to_dict(),
              "applied": sorted(edits), "skipped": skipped}
    storage.write(user, job_id, "result.json", result)
    return {"stage": "applied", "score_after": after.total}


# ---------------- phase 2: application email ----------------

_URL_RE = re.compile(r"https?://[^\s<>()\"']+")


def candidate_profile(tex: str, analysis: dict) -> dict:
    """Name, header links, education line and summary, read from the resume itself."""
    lines = [l.strip() for l in analysis["pdf_text"].splitlines() if l.strip()]
    body_start = max(0, tex.find("\\begin{document}"))
    head_end = tex.find("\\section", body_start)
    header = tex[body_start:head_end if head_end > 0 else body_start + 2000]
    links = [u for u in re.findall(r"\\(?:href|url)\{([^}]*)\}", header) if u.startswith("http")]
    edu = ""
    for i, l in enumerate(lines):
        if l.lower() == "education" and i + 1 < len(lines):
            edu = " ".join(lines[i + 1:i + 3])
            break
    summary = next((b["text"] for b in analysis["blocks"] if b["kind"] == "summary"), "")
    return {"name": lines[0] if lines else "", "links": links, "education": edu[:200], "summary": summary}


def resume_projects(analysis: dict) -> list[dict]:
    projects: dict[str, dict] = {}
    for b in analysis["blocks"]:
        if b["kind"] != "bullet" or not b.get("context"):
            continue
        name, *stack = b["context"].split(" | ")
        p = projects.setdefault(name, {"name": name, "stack": ", ".join(stack), "links": b.get("links", []),
                                       "bullets": []})
        p["bullets"].append(b["text"])
    return list(projects.values())


def check_email(body: str, subject: str, known_text: str, known_links: set[str]) -> list[str]:
    """Warnings for anything in the email that isn't backed by the resume."""
    warnings = []
    nums = set(re.findall(r"\d+(?:[.,]\d+)?", known_text))
    text = _URL_RE.sub(" ", subject + "\n" + body)   # digits inside links are checked as links
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", " ", text)
    for n in re.findall(r"(?<![\w])\d+(?:[.,]\d+)?", text):
        if n not in nums:
            warnings.append(f"The number {n} isn't in your resume.")
    for u in _URL_RE.findall(body):
        if u.rstrip(".,;") not in known_links:
            warnings.append(f"The link {u} isn't in your resume.")
    return sorted(set(warnings))


async def draft_email(router: ModelRouter, user: str, job_id: str, recipient: str, recipient_name: str,
                      tone: str, progress: Progress) -> dict:
    analysis = storage.read_json(user, job_id, "analysis.json")
    if not analysis:
        raise PipelineError("Run the analysis first.")
    tex = storage.read(user, job_id, "original.tex").decode("utf-8")
    jd = analysis["jd"]
    cand = candidate_profile(tex, analysis)
    projects = resume_projects(analysis)

    await progress("email", "Writing the email for this job")
    payload = {"job": {k: jd.get(k) for k in ("title", "company", "location", "employment_type",
                                               "responsibilities", "hard_skills", "keywords")},
               "candidate": cand, "projects": projects, "tone": tone, "recipient_name": recipient_name}
    draft, model = await router.complete_json("email_draft", payload, EmailDraft)

    known_text = analysis["pdf_text"] + "\n" + "\n".join(b["text"] for b in analysis["blocks"])
    known_links = set(cand["links"]) | {u for p in projects for u in p["links"]}
    has_revised = storage.read(user, job_id, "revised.pdf") is not None
    email = {"to": recipient or jd.get("apply_email") or "", "subject": draft.subject.strip(),
             "body": draft.body.strip(), "projects_used": draft.projects_used,
             "warnings": check_email(draft.body, draft.subject, known_text, known_links),
             "attachment": "revised.pdf" if has_revised else "original.pdf", "model": model, "sent": []}
    old = storage.read_json(user, job_id, "email.json") or {}
    email["sent"] = old.get("sent", [])
    storage.write(user, job_id, "email.json", email)
    return {"stage": "email_drafted", "warnings": len(email["warnings"])}


# ---------------- best jobs for this resume ----------------

async def _resume_text(user: str, job_id: str, progress: Progress) -> str:
    """Plain text of the resume: from the analysis if there is one, else compile the .tex."""
    analysis = storage.read_json(user, job_id, "analysis.json")
    if analysis and analysis.get("pdf_text"):
        return analysis["pdf_text"]
    pdf = storage.read(user, job_id, "original.pdf")
    if pdf is None and storage.read(user, job_id, "original.tex") is None:
        from . import pdf_import       # uploaded a PDF: its text is all this step needs
        try:
            return pdf_import.read_pdf(storage.read(user, job_id, "source.pdf"))["text"]
        except ValueError as e:
            raise PipelineError(str(e))
    if pdf is None:
        await progress("compile", "Compiling your resume")
        tex = storage.read(user, job_id, "original.tex").decode("utf-8")
        res = await asyncio.to_thread(compile_pdf, tex)
        if not res.ok:
            from .latex.repair import candidates
            for fixed, _ in candidates(tex):
                r2 = await asyncio.to_thread(compile_pdf, fixed)
                if r2.ok:
                    res = r2
                    break
        if not res.ok:
            raise PipelineError("Your .tex file doesn't compile on the server:\n" + res.log)
        pdf = res.pdf
        storage.write(user, job_id, "original.pdf", pdf)
    return ats.pdf_facts(pdf)["text"]


async def recommend(router: ModelRouter, user: str, job_id: str, location: str, remote: bool,
                    progress: Progress, redis=None) -> dict:
    from .config import settings
    text = await _resume_text(user, job_id, progress)

    await progress("profile", "Working out which roles your resume fits")
    profile, model = await router.complete_json("resume_profile", {"resume_text": text[:15000]}, ResumeProfile)
    roles = [r for r in profile.target_roles if r.title.strip()][:4]
    if not roles:
        raise PipelineError("Couldn't tell which roles this resume fits. Add a summary or more project detail.")

    where = location.strip() or (profile.locations[0] if profile.locations else "") or settings.jobs_default_location
    level = profile.experience_level
    vocab: dict[str, list[str]] = {s: [] for s in profile.skills}
    for term in jobs_search.settings_vocab():
        vocab.setdefault(term, [])

    hits: list[jobs_search.JobHit] = []
    providers: set[str] = set()
    errors: list[str] = []
    role_out = []
    for r in roles:
        await progress("search", f"Searching for {r.title} jobs in {where}")
        intern = (r.seniority or level) in ("intern", "student") or "intern" in r.title.lower()
        li = jobs_search.linkedin_params(r.title, where, internship=intern, level=r.seniority or level,
                                         remote=remote)
        found = await jobs_search.search(r.title + (" remote" if remote else ""), where, li, redis)
        for h in found["hits"]:
            h.role = h.role or r.title
        hits += found["hits"]
        providers.update(found["providers"])
        errors += [e for e in found["errors"] if e not in errors]
        role_out.append({**r.model_dump(), "linkedin_search": jobs_search.linkedin_url(li)})

    await progress("rank", "Ranking jobs by how well your resume fits them")
    ranked = jobs_search.score_hits(jobs_search.dedupe(hits), vocab, text,
                                    jobs_search.title_words(*[r.title for r in roles]), level)
    rec = {"profile": profile.model_dump(), "roles": role_out, "location": where, "remote": remote,
           "jobs": [h.to_dict() for h in ranked[:30]], "providers": sorted(providers), "errors": errors,
           "linkedin_enabled": settings.linkedin_jobs, "model": model}
    storage.write(user, job_id, "recommend.json", rec)
    return {"stage": "recommended", "jobs": len(rec["jobs"])}
