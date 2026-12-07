"""HR contacts, LinkedIn jobs and resume-based job suggestions."""
import asyncio
from pathlib import Path

import httpx
import pytest

from app import hr_contacts, jobs_search, pipeline, storage
from app.config import settings
from app.llm.router import ModelRouter
from app.schemas import Contact, JDProfile, Skill

FIX = Path(__file__).parent / "fixtures"


class FakeRedis:
    def __init__(self):
        self.d = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v, ex=None):
        self.d[k] = v.encode() if isinstance(v, str) else v


# ---------------- HR contacts ----------------

@pytest.mark.parametrize("value,expected", [
    ("https://www.acme.io/careers", "acme.io"), ("acme.co.in", "acme.co.in"), ("jane@hr.acme.com", "hr.acme.com"),
    ("someone@gmail.com", None), ("https://www.linkedin.com/company/acme", None), ("not a domain", None), (None, None)])
def test_domain_of(value, expected):
    assert hr_contacts.domain_of(value) == expected


def test_posting_contacts_and_guesses_without_hunter(monkeypatch):
    monkeypatch.setattr(settings, "hunter_key", "")
    monkeypatch.setattr(settings, "tomba_key", "")
    monkeypatch.setattr(settings, "jobs_mock", False)
    monkeypatch.setattr(settings, "website_scan", False)
    jd = JDProfile(title="ML Intern", company="Acme", apply_email="careers@acme.io",
                   contacts=[Contact(name="Priya", role="HR Manager", email="priya@acme.io"),
                             Contact(name="Bad", email="not-an-email")])
    res = asyncio.run(hr_contacts.find(jd))
    emails = [c["email"] for c in res["contacts"]]
    assert res["domain"] == "acme.io"
    assert emails == ["careers@acme.io", "priya@acme.io", ""]           # real addresses: no guesses added
    assert any(c["name"] == "Bad" and c["email"] == "" for c in res["contacts"])
    # no real address anywhere -> labelled guesses
    res = asyncio.run(hr_contacts.find(JDProfile(title="ML Intern", company="Acme", company_website="acme.io")))
    assert [c["email"] for c in res["contacts"]] == ["careers@acme.io", "hr@acme.io", "jobs@acme.io"]
    assert all(c["source"] == "guess" for c in res["contacts"])


def test_hunter_hr_search_falls_back_to_recruiter_titles(monkeypatch):
    monkeypatch.setattr(settings, "hunter_key", "hk")
    monkeypatch.setattr(settings, "jobs_mock", False)
    monkeypatch.setattr(settings, "website_scan", False)
    calls = []

    def handler(req: httpx.Request):
        calls.append(dict(req.url.params))
        if req.url.params.get("department") == "hr":
            return httpx.Response(200, json={"data": {"domain": "acme.io", "emails": []}})
        return httpx.Response(200, json={"data": {"domain": "acme.io", "emails": [
            {"value": "cto@acme.io", "first_name": "A", "last_name": "B", "position": "CTO", "confidence": 99},
            {"value": "meera@acme.io", "first_name": "Meera", "last_name": "K", "position": "Talent Acquisition",
             "confidence": 91, "department": "management"},
            {"value": "careers@acme.io", "type": "generic", "confidence": 80}]}})

    redis = FakeRedis()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    jd = JDProfile(title="ML Intern", company="Acme", company_website="acme.io")
    res = asyncio.run(hr_contacts.find(jd, redis=redis, client=client))
    assert [c["email"] for c in res["contacts"]] == ["meera@acme.io", "careers@acme.io"]
    assert res["contacts"][0]["name"] == "Meera K" and res["contacts"][0]["source"] == "hunter"
    assert calls[0]["domain"] == "acme.io" and calls[0]["api_key"] == "hk"
    # second lookup comes from the cache, so Hunter quota isn't spent again
    asyncio.run(hr_contacts.find(jd, redis=redis, client=client))
    assert len(calls) == 2


def test_hunter_by_company_name_and_bad_key(monkeypatch):
    monkeypatch.setattr(settings, "hunter_key", "hk")
    monkeypatch.setattr(settings, "tomba_key", "")
    monkeypatch.setattr(settings, "jobs_mock", False)

    def handler(req: httpx.Request):
        assert req.url.params["company"] == "Acme" and "domain" not in req.url.params
        return httpx.Response(401, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    res = asyncio.run(hr_contacts.find(JDProfile(title="X", company="Acme"), client=client))
    assert res["contacts"] == [] and "API key" in res["errors"][0]


# ---------------- LinkedIn ----------------

CARDS = """
<li><div class="base-card base-search-card job-search-card" data-entity-urn="urn:li:jobPosting:4101">
  <a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/ml-engineer-intern-at-acme-4101?position=1&refId=x"></a>
  <div class="base-search-card__info"><h3 class="base-search-card__title"> ML Engineer Intern </h3>
  <h4 class="base-search-card__subtitle"><a>Acme</a></h4>
  <div class="base-search-card__metadata"><span class="job-search-card__location">Bengaluru, Karnataka, India</span>
  <time class="job-search-card__listdate--new" datetime="2026-12-04">2 days ago</time></div></div></div></li>
<li><a class="base-card" href="https://www.linkedin.com/jobs/view/senior-ml-engineer-4102?trk=x">
  <h3 class="base-search-card__title">Senior ML Engineer</h3><h4 class="base-search-card__subtitle">Globex</h4></a></li>
<li><div>no job here</div></li>
"""
POSTING = """<ul class="description__job-criteria-list"><li class="description__job-criteria-item">
<h3 class="description__job-criteria-subheader">Seniority level</h3><span>Internship</span></li></ul>
<div class="show-more-less-html__markup"><p>We use <b>Python</b> and PyTorch.</p><ul><li>Docker</li></ul></div>"""


def test_parse_linkedin_cards():
    hits = jobs_search.parse_linkedin_cards(CARDS)
    assert [h.id for h in hits] == ["li4101", "li4102"]
    a, b = hits
    assert a.title == "ML Engineer Intern" and a.company == "Acme" and a.posted == "2026-12-04"
    assert a.url == a.linkedin_url == "https://www.linkedin.com/jobs/view/4101/"
    assert b.company == "Globex" and b.location == "" and b.source == "LinkedIn"


def test_linkedin_provider_fetches_descriptions(monkeypatch):
    monkeypatch.setattr(settings, "linkedin_details", 1)
    seen = []

    def handler(req: httpx.Request):
        seen.append(req.url.path)
        if "seeMoreJobPostings" in req.url.path:
            assert req.url.params["keywords"] == "ML Engineer" and req.url.params["f_JT"] == "I"
            return httpx.Response(200, text=CARDS if req.url.params["start"] == "0" else "")
        return httpx.Response(200, text=POSTING)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    params = jobs_search.linkedin_params("ML Engineer", "Bengaluru, India", internship=True)
    hits = asyncio.run(jobs_search._linkedin(client, params))
    assert len(hits) == 2
    assert hits[0].description.startswith("Seniority level: Internship") and "PyTorch" in hits[0].description
    assert hits[1].description == ""                                    # only LINKEDIN_DETAILS pages fetched
    assert seen.count("/jobs-guest/jobs/api/jobPosting/4101") == 1


def test_linkedin_throttle_is_reported(monkeypatch):
    monkeypatch.setattr(settings, "linkedin_jobs", True)
    monkeypatch.setattr(settings, "jsearch_key", "")
    monkeypatch.setattr(settings, "adzuna_id", "")
    monkeypatch.setattr(settings, "jobs_mock", False)
    real = httpx.AsyncClient

    def fake_client(**kw):
        kw.pop("transport", None)
        return real(transport=httpx.MockTransport(lambda r: httpx.Response(429)), **kw)

    monkeypatch.setattr(jobs_search.httpx, "AsyncClient", fake_client)
    out = asyncio.run(jobs_search.search("ML Engineer", "Bengaluru"))
    assert out["hits"] == [] and out["errors"][0].startswith("LinkedIn: LinkedIn is limiting")


def test_linkedin_params_filters():
    p = jobs_search.linkedin_params("Data Analyst", "Pune, India", level="entry", remote=True, days=1)
    assert p == {"keywords": "Data Analyst", "f_TPR": "r86400", "location": "Pune", "f_E": "2", "f_WT": "2"}


def test_dedupe_keeps_richer_hit_and_linkedin_link():
    a = jobs_search.JobHit(id="1", title="ML Engineer Intern", company="Acme", location="", url="u1",
                           source="LinkedIn", linkedin_url="https://www.linkedin.com/jobs/view/1/")
    b = jobs_search.JobHit(id="2", title="ML Engineer - Intern", company="acme", location="", url="u2",
                           source="JSearch", description="long description with Python")
    out = jobs_search.dedupe([a, b])
    assert len(out) == 1 and out[0].source == "JSearch" and out[0].linkedin_url.endswith("/1/")


def test_junior_resume_pushes_senior_jobs_down():
    vocab = {"Python": [], "PyTorch": []}
    hits = [jobs_search.JobHit(id="s", title="Senior ML Engineer", company="X", location="", url="u", source="t",
                               description="Python, PyTorch. 5+ years of experience."),
            jobs_search.JobHit(id="j", title="ML Engineer Intern", company="Y", location="", url="u", source="t",
                               description="Python, PyTorch")]
    out = jobs_search.score_hits(hits, vocab, "Python PyTorch", jobs_search.title_words("ML Engineer"), "student")
    assert [h.id for h in out] == ["j", "s"]
    assert out[1].flags == ["Senior role", "Asks for 5+ years"] and out[1].match == 50
    same = jobs_search.score_hits(hits, vocab, "Python PyTorch", set(), "senior")
    assert all(h.match == 90 and not h.flags for h in same)


# ---------------- best jobs for a resume ----------------

def _run_recommend(tmp_path, monkeypatch, with_analysis: bool):
    monkeypatch.setattr(storage, "ROOT", tmp_path)
    monkeypatch.setattr(settings, "llm_mock", True)
    monkeypatch.setattr(settings, "jobs_mock", True)
    storage.write("me", "rec1", "original.tex", (FIX / "jake_resume.tex").read_text())
    if with_analysis:
        storage.write("me", "rec1", "analysis.json",
                      {"pdf_text": "Jane Doe\nPython PyTorch Deep Learning OpenCV FastAPI\nProjects"})
    redis = FakeRedis()
    steps = []

    async def progress(stage, msg):
        steps.append(stage)

    router = ModelRouter(redis, None)
    out = asyncio.run(pipeline.recommend(router, "me", "rec1", "", False, progress, redis))
    return out, storage.read_json("me", "rec1", "recommend.json"), steps


def test_recommend_from_analysis(tmp_path, monkeypatch):
    out, rec, steps = _run_recommend(tmp_path, monkeypatch, with_analysis=True)
    assert out["stage"] == "recommended" and out["jobs"] == len(rec["jobs"]) > 0
    assert "compile" not in steps and steps.count("search") == len(rec["roles"]) == 3
    assert rec["roles"][0]["title"] == "Machine Learning Engineer Intern"
    assert rec["roles"][0]["linkedin_search"].startswith("https://www.linkedin.com/jobs/search/?")
    assert "f_JT=I" in rec["roles"][0]["linkedin_search"]
    assert rec["location"] == settings.jobs_default_location
    matches = [j["match"] for j in rec["jobs"]]
    assert matches == sorted(matches, reverse=True)
    assert rec["jobs"][0]["role"] and len({j["id"] for j in rec["jobs"]}) == len(rec["jobs"])


def test_recommend_compiles_tex_when_no_analysis(tmp_path, monkeypatch):
    out, rec, steps = _run_recommend(tmp_path, monkeypatch, with_analysis=False)
    assert steps[0] == "compile" and storage.read("me", "rec1", "original.pdf")
    assert rec["profile"]["skills"]
