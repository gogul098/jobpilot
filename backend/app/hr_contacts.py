"""Find who to email about a job: HR, recruiters and hiring addresses.

Sources, best first:
1. The posting itself: people and emails the job description names (extracted in jd_extract).
2. Hunter.io domain search (optional, HUNTER_API_KEY): public HR / talent emails at the company's
   domain, each with a confidence score. Free plan: a small monthly quota, so results are cached
   for 7 days per company.
3. Common hiring inboxes (careers@, hr@, jobs@) at the company's domain, only when Hunter isn't
   configured. These are guesses and are labelled so: an address that bounces hurts your Gmail
   reputation, so the user picks them deliberately.

Nothing here scrapes LinkedIn or guesses personal addresses.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse

import httpx

from .config import settings
from .schemas import JDProfile

HUNTER_URL = "https://api.hunter.io/v2/domain-search"
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}$")
FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com",
             "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "rediffmail.com", "zoho.com",
             "yandex.com", "gmx.com", "mail.com"}
JOB_BOARDS = {"linkedin.com", "naukri.com", "indeed.com", "glassdoor.com", "internshala.com", "wellfound.com",
              "angel.co", "lever.co", "greenhouse.io", "workday.com", "myworkdayjobs.com", "unstop.com",
              "instahyre.com", "foundit.in", "monster.com", "ashbyhq.com", "smartrecruiters.com"}
HR_WORDS = re.compile(r"recruit|talent|\bhr\b|human resource|people|hiring|staffing|acquisition|campus", re.I)
GENERIC_INBOXES = ("careers", "hr", "jobs")


def domain_of(value: str | None) -> str | None:
    """'https://www.acme.com/careers' / 'acme.com' / 'jane@acme.com' -> 'acme.com'. None for free mail and job boards."""
    if not value:
        return None
    v = value.strip().lower()
    if "@" in v and " " not in v:
        v = v.rsplit("@", 1)[1]
    else:
        if "//" not in v:
            v = "//" + v
        v = urlparse(v).hostname or ""
    v = v.removeprefix("www.").strip(".")
    if not re.fullmatch(r"([a-z0-9-]+\.)+[a-z]{2,}", v):
        return None
    root = ".".join(v.split(".")[-2:])
    if v in FREE_MAIL or root in FREE_MAIL or v in JOB_BOARDS or root in JOB_BOARDS:
        return None
    return v


def company_domain(jd: JDProfile) -> str | None:
    for cand in [jd.company_website, jd.apply_email, *[c.email for c in jd.contacts]]:
        d = domain_of(cand)
        if d:
            return d
    return None


def from_posting(jd: JDProfile) -> list[dict]:
    out: list[dict] = []
    for c in jd.contacts:
        email = (c.email or "").strip()
        if email and not EMAIL_RE.match(email):
            email = ""
        if email or c.name:
            out.append({"email": email, "name": (c.name or "").strip(), "role": (c.role or "").strip(),
                        "source": "posting", "confidence": None, "linkedin": ""})
    if jd.apply_email and EMAIL_RE.match(jd.apply_email.strip()):
        if not any(o["email"].lower() == jd.apply_email.strip().lower() for o in out):
            out.insert(0, {"email": jd.apply_email.strip(), "name": "", "role": "Address in the posting",
                           "source": "posting", "confidence": None, "linkedin": ""})
    return out


def _parse_hunter(data: dict, hr_only: bool) -> list[dict]:
    out = []
    for e in (data.get("data") or {}).get("emails") or []:
        role = e.get("position") or ""
        dept = e.get("department") or ""
        is_generic = e.get("type") == "generic"
        if hr_only and not (dept == "hr" or HR_WORDS.search(role)
                            or (is_generic and e.get("value", "").split("@")[0] in ("careers", "hr", "jobs", "recruitment", "hiring", "talent"))):
            continue
        name = " ".join(x for x in [e.get("first_name"), e.get("last_name")] if x)
        out.append({"email": e.get("value", ""), "name": name, "role": role or ("Hiring inbox" if is_generic else ""),
                    "source": "hunter", "confidence": e.get("confidence"), "linkedin": e.get("linkedin") or ""})
    return [o for o in out if EMAIL_RE.match(o["email"])]


async def _hunter(client: httpx.AsyncClient, domain: str | None, company: str | None) -> tuple[list[dict], str | None]:
    """HR emails at the company. Returns (contacts, domain Hunter resolved)."""
    base = {"api_key": settings.hunter_key, "limit": 10}
    base.update({"domain": domain} if domain else {"company": company})
    r = await client.get(HUNTER_URL, params={**base, "department": "hr"})
    if r.status_code == 401:
        raise RuntimeError("Hunter rejected the API key (check HUNTER_API_KEY).")
    if r.status_code == 429:
        raise RuntimeError("Hunter's monthly free quota is used up.")
    r.raise_for_status()
    data = r.json()
    found = _parse_hunter(data, hr_only=False)
    resolved = (data.get("data") or {}).get("domain") or domain
    if not found:  # no one tagged HR: look at everyone and keep recruiter-like titles and hiring inboxes
        r = await client.get(HUNTER_URL, params=base)
        if r.status_code == 200:
            data = r.json()
            found = _parse_hunter(data, hr_only=True)
            resolved = (data.get("data") or {}).get("domain") or resolved
    found.sort(key=lambda o: -(o["confidence"] or 0))
    return found, resolved


def _guesses(domain: str) -> list[dict]:
    return [{"email": f"{box}@{domain}", "name": "", "role": "Common hiring inbox (unverified guess, may bounce)",
             "source": "guess", "confidence": None, "linkedin": ""} for box in GENERIC_INBOXES]


def linkedin_people_search(company: str | None) -> str:
    """LinkedIn people search for recruiters at the company, for the user to open themselves."""
    from urllib.parse import urlencode
    q = f"{company} recruiter OR talent acquisition OR HR" if company else "recruiter"
    return "https://www.linkedin.com/search/results/people/?" + urlencode({"keywords": q})


async def find(jd: JDProfile, redis=None, client: httpx.AsyncClient | None = None) -> dict:
    domain = company_domain(jd)
    result = {"company": jd.company, "domain": domain, "contacts": from_posting(jd), "providers": ["posting"],
              "errors": [], "linkedin_people": linkedin_people_search(jd.company), "hunter": bool(settings.hunter_key)}

    if settings.jobs_mock:
        from .llm.mock import mock_contacts
        result["contacts"] += mock_contacts(jd, domain)
        result["providers"].append("mock")
    elif settings.hunter_key and (domain or jd.company):
        key = "hr:" + (domain or (jd.company or "").lower())
        cached = await redis.get(key) if redis is not None else None
        if cached:
            found, resolved = json.loads(cached)
        else:
            own = client is None
            client = client or httpx.AsyncClient(timeout=20)
            try:
                found, resolved = await _hunter(client, domain, jd.company)
                if redis is not None:
                    await redis.set(key, json.dumps([found, resolved]), ex=7 * 86400)
            except Exception as e:
                found, resolved = [], domain
                result["errors"].append(f"Hunter: {str(e)[:160]}")
            finally:
                if own:
                    await client.aclose()
        result["contacts"] += found
        result["domain"] = result["domain"] or resolved
        result["providers"].append("Hunter")
    elif domain:
        result["contacts"] += _guesses(domain)

    seen, unique = set(), []
    for c in result["contacts"]:
        k = (c["email"] or c["name"]).lower()
        if k and k not in seen:
            seen.add(k)
            unique.append(c)
    result["contacts"] = unique[:15]
    return result
