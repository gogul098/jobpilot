"""Deterministic stand-in for the LLM (LLM_MOCK=1) so the pipeline and UI run offline."""
from __future__ import annotations

import re


def mock_response(task: str, payload: dict) -> dict:
    if task == "jd_extract":
        text = payload["jd_text"]
        known = ["Python", "PyTorch", "TensorFlow", "Computer Vision", "NLP", "LLM", "SQL", "Docker",
                 "Kubernetes", "AWS", "FastAPI", "React", "Machine Learning", "Deep Learning", "Git",
                 "Transformers", "OpenCV", "Spark", "Statistics", "C++", "Java"]
        skills = [{"name": k, "importance": "must", "aliases": []} for k in known
                  if re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", text, re.I)]
        email = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
        first = text.strip().splitlines()[0][:80] if text.strip() else "Role"
        return {"title": first, "work_mode": "unknown", "hard_skills": skills,
                "keywords": [], "apply_email": email.group(0) if email else None,
                "responsibilities": [], "eligibility": [], "interview_focus": ["Mock mode: set GROQ_API_KEY"]}
    if task == "revise":
        revs = []
        terms = payload.get("skills_not_shown", []) + payload.get("confirmed_skills", [])
        bullets = [b for b in payload["blocks"] if b["kind"] == "bullet"]
        if bullets:  # lazy keyword tail, to show the style check blocking it
            b = bullets[0]
            revs.append({"id": b["id"], "new_text": b["text"].rstrip(".") + ", using " + ", ".join(terms[:3] or ["Python"]),
                         "reason": "Mock: tacks keywords on.", "keywords_added": terms[:3]})
        for b in bullets:
            new = re.sub(r"^(Made|Created|Did)\b", "Leveraged skills and developed", b["text"])
            if new != b["text"]:
                revs.append({"id": b["id"], "new_text": new, "keywords_added": [],
                             "reason": "Mock: stronger opening verb (the humanizer cleans 'Leveraged')."})
        for t, b in zip(terms, reversed(bullets)):
            words = b["text"].split(" ", 2)
            if len(words) == 3:   # work the term into the sentence, not onto the end
                revs.append({"id": b["id"], "new_text": f"{words[0]} {words[1]} {t} {words[2]}",
                             "reason": f"Mock: shows {t} where it was used.", "keywords_added": [t]})
        summary = next((b for b in payload["blocks"] if b["kind"] == "summary"), None)
        if summary:
            revs.append({"id": summary["id"], "new_text": "Student who builds and ships applied ML projects end to end.",
                         "reason": "Mock: summary as a pitch.", "keywords_added": []})
        lines = payload.get("skill_lines") or []
        return {"revisions": revs, "missing_skills": payload.get("missing_skills", []),
                "skill_placements": [{"skill": c, "category": lines[-1]} for c in payload.get("confirmed_skills", []) if lines],
                "general_advice": ["Mock mode is on."]}
    if task == "humanize":
        return {"items": [{"id": it["id"], "text": it["draft"].replace(" in order to ", " to ")} for it in payload["items"]]}
    if task == "email_draft":
        job, cand, projects = payload["job"], payload["candidate"], payload["projects"][:2]
        greet = f"Hi {payload['recipient_name']}," if payload.get("recipient_name") else f"Hello {job.get('company') or 'hiring'} team,"
        lines = [f"- {p['name']}: {p['bullets'][0] if p['bullets'] else ''} {p['links'][0] if p['links'] else ''}".strip()
                 for p in projects]
        body = (f"{greet}\n\n{cand['education']}. I'm applying for the {job['title']} role.\n\n"
                + "\n".join(lines) + "\n\nMy resume is attached. Happy to walk you through either project on a call.\n\n"
                + f"{cand['name']}\n" + "\n".join(cand["links"]))
        return {"subject": f"Application: {job['title']} - {cand['name']}", "body": body,
                "projects_used": [p["name"] for p in projects]}
    if task == "resume_profile":
        text = payload["resume_text"]
        known = ["Python", "PyTorch", "TensorFlow", "Computer Vision", "NLP", "LLM", "SQL", "Docker", "FastAPI",
                 "React", "Machine Learning", "Deep Learning", "Git", "OpenCV", "LangGraph", "RAG", "Java", "AWS"]
        skills = [k for k in known if re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", text, re.I)]
        ml = any(s in skills for s in ("PyTorch", "TensorFlow", "Machine Learning", "Deep Learning"))
        roles = ([{"title": "Machine Learning Engineer Intern", "seniority": "intern", "why": "Mock: ML projects."},
                  {"title": "AI Engineer Intern", "seniority": "intern", "why": "Mock: LLM work."}] if ml else [])
        roles.append({"title": "Software Engineer Intern", "seniority": "intern", "why": "Mock: general fit."})
        first = text.strip().splitlines()[0][:60] if text.strip() else None
        return {"name": first, "experience_level": "student", "target_roles": roles, "skills": skills,
                "domains": [], "locations": []}
    raise KeyError(task)


def mock_contacts(jd, domain: str | None) -> list[dict]:
    """Fake HR contacts for offline demos (JOBS_MOCK=1)."""
    d = domain or "example.com"
    return [{"email": f"priya.raman@{d}", "name": "Priya Raman", "role": "Talent Acquisition Lead",
             "source": "hunter", "confidence": 94, "linkedin": ""},
            {"email": f"careers@{d}", "name": "", "role": "Hiring inbox", "source": "hunter",
             "confidence": 82, "linkedin": ""}]


def mock_jobs(jd) -> list[dict]:
    """Fake search results for offline demos (JOBS_MOCK=1)."""
    rows = [("ML Engineer Intern", "Northwind AI", "Bengaluru, Karnataka, India", "Python, PyTorch, Docker, computer vision, SQL"),
            ("AI Engineer Intern - LLM Agents", "Contoso Labs", "Chennai, Tamil Nadu, India", "Python, LangGraph, RAG, FastAPI, LLM evaluation"),
            ("Data Science Intern", "Fabrikam Analytics", "Hyderabad, Telangana, India", "Python, SQL, Pandas, Statistics, Tableau"),
            ("Backend Developer Intern", "Tailspin Tech", "Coimbatore, Tamil Nadu, India", "Java, Spring, Kubernetes, AWS, Kafka"),
            ("Computer Vision Research Intern", "Adatum Robotics", "Bengaluru, Karnataka, India", "PyTorch, OpenCV, segmentation, Deep Learning")]
    out = []
    for i, (t, c, l, d) in enumerate(rows):
        out.append({"id": f"mock{i}", "title": t, "company": c, "location": l, "source": "Mock",
                    "url": f"https://example.com/jobs/{i}", "posted": f"2026-11-{18 - i:02d}",
                    "description": f"{t} at {c}. Requirements: {d}.",
                    "linkedin_url": f"https://www.linkedin.com/jobs/view/{4000000000 + i}/" if i % 2 == 0 else ""})
    return out
