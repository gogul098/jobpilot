"""Find jobs similar to the one being analysed, and rank them against the user's resume.

Providers (each optional, set its key to enable):
- JSearch (RapidAPI): aggregates Google for Jobs, which includes LinkedIn, Indeed, Naukri,
  Glassdoor and company career pages. Often returns a direct LinkedIn apply link.
- Adzuna: free official API with India coverage.
- LinkedIn (opt-in, LINKEDIN_JOBS=1): LinkedIn's public, logged-out job search pages, the same
  ones anyone sees without an account. Gives real LinkedIn postings with their descriptions.
Without any of these, only the LinkedIn search link is offered.

We never log in to LinkedIn or submit applications automatically: that breaks LinkedIn's
user agreement and gets accounts restricted. The user opens the link and applies.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urlencode

import httpx

from .ats.synonyms import variants
from .config import settings
from .schemas import JDProfile


@dataclass
class JobHit:
    id: str
    title: str
    company: str
    location: str
    url: str
    source: str
    posted: str = ""
    description: str = ""
    linkedin_url: str = ""
    match: int = 0                    # 0-100, how well your resume covers this job's skills
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)   # e.g. "Senior role", "Asks for 5+ years"
    role: str = ""                    # for resume suggestions: which target role found it

    def to_dict(self) -> dict:
        d = asdict(self)
        d["description"] = self.description[:6000]
        return d


LI_LEVEL = {"student": "1", "intern": "1", "entry": "2", "junior": "2", "associate": "3", "mid": "4", "senior": "4"}


def linkedin_params(keywords: str, location: str | None = None, internship: bool = False,
                    level: str | None = None, remote: bool = False, days: int = 7) -> dict:
    """LinkedIn job-search filters: f_TPR posted within, f_JT job type, f_E experience level, f_WT remote."""
    params = {"keywords": keywords, "f_TPR": f"r{days * 86400}"}
    if location:
        params["location"] = location.split(",")[0].strip()
    if internship:
        params["f_JT"] = "I"
    elif level and level.lower() in LI_LEVEL:
        params["f_E"] = LI_LEVEL[level.lower()]
    if remote:
        params["f_WT"] = "2"
    return params


def linkedin_url(params: dict) -> str:
    return "https://www.linkedin.com/jobs/search/?" + urlencode(params)


def jd_linkedin_params(jd: JDProfile) -> dict:
    return linkedin_params(search_query(jd), jd.location,
                           internship=(jd.employment_type or "").lower().startswith("intern"),
                           remote=jd.work_mode == "remote")


def linkedin_search_url(jd: JDProfile) -> str:
    """A LinkedIn job search for similar roles posted in the last week (no login needed to open)."""
    return linkedin_url(jd_linkedin_params(jd))


def search_query(jd: JDProfile) -> str:
    title = re.sub(r"[\(\[].*?[\)\]]", "", jd.title).split(" - ")[0].split(",")[0].strip()
    title = re.sub(r"\s+", " ", title)[:60]
    must = [s.name for s in jd.hard_skills if s.importance == "must"][:2]
    return " ".join([title, *must]).strip()


def _hid(*parts: str) -> str:
    return hashlib.sha1("|".join(p.lower().strip() for p in parts).encode()).hexdigest()[:12]


async def _jsearch(client: httpx.AsyncClient, query: str, location: str) -> list[JobHit]:
    q = f"{query} in {location}" if location else query
    r = await client.get("https://jsearch.p.rapidapi.com/search",
                         params={"query": q, "page": 1, "num_pages": 1, "country": settings.jobs_country,
                                 "date_posted": "month"},
                         headers={"X-RapidAPI-Key": settings.jsearch_key,
                                  "X-RapidAPI-Host": "jsearch.p.rapidapi.com"})
    r.raise_for_status()
    hits = []
    for j in r.json().get("data", []):
        opts = j.get("apply_options") or []
        li = next((o.get("apply_link", "") for o in opts if "linkedin" in (o.get("publisher") or "").lower()), "")
        loc = ", ".join(x for x in [j.get("job_city"), j.get("job_state"), j.get("job_country")] if x)
        hits.append(JobHit(
            id=_hid(j.get("employer_name", ""), j.get("job_title", ""), loc),
            title=j.get("job_title", ""), company=j.get("employer_name", ""), location=loc,
            url=j.get("job_apply_link") or li, source=j.get("job_publisher") or "JSearch",
            posted=(j.get("job_posted_at_datetime_utc") or "")[:10],
            description=j.get("job_description") or "", linkedin_url=li))
    return hits


async def _adzuna(client: httpx.AsyncClient, query: str, location: str) -> list[JobHit]:
    params = {"app_id": settings.adzuna_id, "app_key": settings.adzuna_key, "what": query,
              "results_per_page": 25, "max_days_old": 30, "content-type": "application/json"}
    if location:
        params["where"] = location.split(",")[0]
    r = await client.get(f"https://api.adzuna.com/v1/api/jobs/{settings.jobs_country}/search/1", params=params)
    r.raise_for_status()
    hits = []
    for j in r.json().get("results", []):
        company = (j.get("company") or {}).get("display_name", "")
        loc = (j.get("location") or {}).get("display_name", "")
        hits.append(JobHit(id=_hid(company, j.get("title", ""), loc),
                           title=re.sub(r"<[^>]+>", "", j.get("title", "")), company=company, location=loc,
                           url=j.get("redirect_url", ""), source="Adzuna",
                           posted=(j.get("created") or "")[:10],
                           description=re.sub(r"<[^>]+>", "", j.get("description", ""))))
    return hits


LI_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LI_POSTING = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"
LI_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/131.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}


class Throttled(RuntimeError):
    pass


def parse_linkedin_cards(html: str) -> list[JobHit]:
    """Job cards from LinkedIn's public search results HTML."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    hits = []
    for card in soup.select("li") or soup.select("[data-entity-urn*='jobPosting']"):
        urn_el = card if card.get("data-entity-urn") else card.select_one("[data-entity-urn]")
        urn = urn_el.get("data-entity-urn", "") if urn_el else ""
        link = card.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
        href = (link.get("href") if link else "") or ""
        m = re.search(r"jobPosting:(\d+)", urn) or re.search(r"/jobs/view/(?:[^/?]*-)?(\d+)", href)
        title_el = card.select_one(".base-search-card__title, h3")
        if not m or not title_el:
            continue
        jid = m.group(1)
        company_el = card.select_one(".base-search-card__subtitle, h4")
        loc_el = card.select_one(".job-search-card__location")
        time_el = card.select_one("time")
        url = f"https://www.linkedin.com/jobs/view/{jid}/"
        hits.append(JobHit(id="li" + jid, title=title_el.get_text(" ", strip=True),
                           company=company_el.get_text(" ", strip=True) if company_el else "",
                           location=loc_el.get_text(" ", strip=True) if loc_el else "",
                           url=url, linkedin_url=url, source="LinkedIn",
                           posted=(time_el.get("datetime") or "")[:10] if time_el else ""))
    return hits


def parse_linkedin_posting(html: str) -> tuple[str, dict]:
    """Description text and criteria (seniority, employment type ...) from a public job page."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    desc = soup.select_one(".show-more-less-html__markup, .description__text")
    criteria = {}
    for li in soup.select(".description__job-criteria-item"):
        k, v = li.select_one("h3"), li.select_one("span")
        if k and v:
            criteria[k.get_text(strip=True)] = v.get_text(strip=True)
    return (desc.get_text("\n", strip=True) if desc else ""), criteria


async def _linkedin(client: httpx.AsyncClient, params: dict) -> list[JobHit]:
    hits: list[JobHit] = []
    for start in (0, 10):
        r = await client.get(LI_SEARCH, params={**params, "start": start}, headers=LI_HEADERS)
        if r.status_code in (429, 999):
            if hits:
                break
            raise Throttled("LinkedIn is limiting requests from this server right now. Try again later.")
        if r.status_code == 400 or not r.text.strip():
            break  # no more results
        r.raise_for_status()
        page = parse_linkedin_cards(r.text)
        if not page:
            break
        hits += page
    # Descriptions live on each job's page; fetch a few, gently, so ranking has something to read.
    sem = asyncio.Semaphore(3)

    async def detail(h: JobHit):
        async with sem:
            try:
                r = await client.get(LI_POSTING.format(id=h.id[2:]), headers=LI_HEADERS)
                if r.status_code == 200:
                    desc, crit = parse_linkedin_posting(r.text)
                    level = crit.get("Seniority level", "")
                    h.description = (f"Seniority level: {level}\n" if level else "") + desc
            except httpx.HTTPError:
                pass

    await asyncio.gather(*(detail(h) for h in hits[:max(0, settings.linkedin_details)]))
    return hits


def _found(term: str, aliases: list[str], hay: str) -> bool:
    return any(re.search(r"(?<![a-z0-9+#])" + re.escape(v) + r"(?![a-z0-9+#])", hay) for v in variants(term, aliases))


SENIOR_RE = re.compile(r"\b(senior|sr\.?|lead|staff|principal|manager|head|director|architect|vp)\b", re.I)
YEARS_RE = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years?|yrs?)", re.I)
JUNIOR = {"student", "intern", "internship", "entry", "junior", "fresher", "entry level", "entry-level"}
STOP = {"and", "the", "for", "with", "in", "at", "of", "to", "an", "or", "intern", "internship", "engineer", "developer", "senior", "junior", "role"}


def score_hits(hits: list[JobHit], vocab: dict[str, list[str]], resume_text: str,
               title_words: set[str], level: str | None = None) -> list[JobHit]:
    """Deterministic match: how much of each job's skill vocabulary your resume shows.

    A job that asks for things you have scores high; one built around tools you lack scores low.
    Title overlap with the target role adds 10. For a student/junior resume, senior titles and
    asks of 3+ years cost points, so the list isn't topped by jobs you can't get.
    """
    res = resume_text.lower()
    junior = (level or "").lower() in JUNIOR
    out = []
    for h in hits:
        text = f"{h.title}\n{h.description}".lower()
        wanted = [t for t, al in vocab.items() if _found(t, al, text)]
        h.flags = []
        if not wanted:
            h.match, h.matched, h.missing = 0, [], []
        else:
            have = [t for t in wanted if _found(t, vocab[t], res)]
            h.matched, h.missing = have, [t for t in wanted if t not in have]
            bonus = 10 if any(re.search(r"\b" + re.escape(w) + r"\b", h.title.lower()) for w in title_words) else 0
            h.match = round(90 * len(have) / len(wanted)) + bonus
        if junior:
            if SENIOR_RE.search(h.title):
                h.match -= 30
                h.flags.append("Senior role")
            years = [int(y) for y in YEARS_RE.findall(h.description) if 0 < int(y) < 30]
            if years and min(years) >= 3:
                h.match -= 20
                h.flags.append(f"Asks for {min(years)}+ years")
        h.match = max(0, min(100, h.match))
        out.append(h)
    out.sort(key=lambda h: h.posted, reverse=True)   # newest first among equal matches
    out.sort(key=lambda h: h.match, reverse=True)
    return out


def title_words(*titles: str) -> set[str]:
    return {w for t in titles for w in re.findall(r"[a-z][a-z0-9+#]+", t.lower())} - STOP


def rank(hits: list[JobHit], jd: JDProfile, resume_text: str) -> list[JobHit]:
    """Rank against the analysed job: its skills plus common tech terms."""
    vocab: dict[str, list[str]] = {s.name: s.aliases for s in jd.hard_skills}
    for term in settings_vocab():
        vocab.setdefault(term, [])
    level = jd.seniority or ("intern" if (jd.employment_type or "").lower().startswith("intern") else None)
    return score_hits(hits, vocab, resume_text, title_words(jd.title), level)


def settings_vocab() -> list[str]:
    """Common tech terms used to judge any job, beyond the analysed job's own skills."""
    return ["Python", "Java", "C++", "JavaScript", "TypeScript", "SQL", "Go", "Rust", "React", "Node.js",
            "FastAPI", "Django", "Flask", "Docker", "Kubernetes", "AWS", "Azure", "GCP", "PyTorch",
            "TensorFlow", "Scikit-learn", "Pandas", "NumPy", "Spark", "Hadoop", "Kafka", "Redis",
            "PostgreSQL", "MongoDB", "LangChain", "LangGraph", "RAG", "LLM", "NLP", "Computer Vision",
            "OpenCV", "Machine Learning", "Deep Learning", "Transformers", "Hugging Face", "MLOps",
            "Git", "Linux", "REST API", "Microservices", "Tableau", "Power BI", "Excel", "Statistics"]


def dedupe(hits: list[JobHit]) -> list[JobHit]:
    """One entry per job. When the same job comes from two providers, keep the richer one and its LinkedIn link."""
    by_key: dict[str, JobHit] = {}
    for h in hits:
        if not h.url:
            continue
        k = _hid(h.company, re.sub(r"[^a-z0-9]+", " ", h.title.lower()).strip())
        old = by_key.get(k)
        if old is None:
            by_key[k] = h
        else:
            if len(h.description) > len(old.description):
                h.linkedin_url = h.linkedin_url or old.linkedin_url
                by_key[k] = h
            else:
                old.linkedin_url = old.linkedin_url or h.linkedin_url
    return list(by_key.values())


async def search(query: str, location: str, li_params: dict | None = None, redis=None) -> dict:
    """Raw hits from every configured provider. Cached 6 hours: the free API quotas are small."""
    li_params = li_params or linkedin_params(query, location)
    key = "jobsearch:" + hashlib.sha1(json.dumps([query.lower(), (location or "").lower(), li_params,
                                                  settings.linkedin_jobs], sort_keys=True).encode()).hexdigest()
    if redis is not None:
        cached = await redis.get(key)
        if cached:
            raw = json.loads(cached)
            return {**raw, "hits": [JobHit(**h) for h in raw["hits"]]}
    out = {"hits": [], "providers": [], "errors": []}
    if settings.jobs_mock:
        from .llm.mock import mock_jobs
        out["hits"] = [JobHit(**h) for h in mock_jobs(None)]
        out["providers"].append("mock")
    else:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            providers = [("JSearch", bool(settings.jsearch_key), lambda: _jsearch(client, query, location)),
                         ("Adzuna", bool(settings.adzuna_id and settings.adzuna_key), lambda: _adzuna(client, query, location)),
                         ("LinkedIn", settings.linkedin_jobs, lambda: _linkedin(client, li_params))]
            enabled = [(n, fn) for n, on, fn in providers if on]
            results = await asyncio.gather(*(fn() for _, fn in enabled), return_exceptions=True)
            for (name, _), res in zip(enabled, results):
                if isinstance(res, Exception):   # one provider failing shouldn't hide the others
                    out["errors"].append(f"{name}: {str(res)[:160]}")
                else:
                    out["hits"] += res
                    out["providers"].append(name)
    if redis is not None and out["hits"]:
        await redis.set(key, json.dumps({**out, "hits": [asdict(h) for h in out["hits"]]}), ex=6 * 3600)
    return out


async def find_similar(jd: JDProfile, resume_text: str, limit: int = 20, redis=None) -> dict:
    query = search_query(jd)
    location = jd.location or settings.jobs_default_location
    li = jd_linkedin_params(jd)
    found = await search(query, location, li, redis)
    jobs = rank(dedupe(found["hits"]), jd, resume_text)[:limit]
    return {"query": query, "location": location, "linkedin_search": linkedin_url(li),
            "linkedin_enabled": settings.linkedin_jobs, "jobs": [h.to_dict() for h in jobs],
            "providers": found["providers"], "errors": found["errors"]}
