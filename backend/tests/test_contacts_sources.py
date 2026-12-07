"""Free company-website scan and Tomba.io, and the order the sources are tried in."""
import asyncio

import httpx
import pytest

from app import hr_contacts
from app.config import settings
from app.schemas import JDProfile

HOME = """<html><body><a href="/careers">Careers</a>
<footer>Write to <a href="mailto:info@acme.io?subject=Hi">info@acme.io</a> · press@acme.io · no-reply@acme.io
<img src="logo@2x.png"></footer></body></html>"""
CAREERS = """<h1>Join us</h1><p>Send your CV to careers&#64;acme.io or talk to
Meera Rao, Talent Lead: meera.rao [at] acme [dot] io. Partners: jobs@recruitfirm.com</p>"""


class FakeRedis:
    def __init__(self):
        self.d = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v, ex=None):
        self.d[k] = v.encode() if isinstance(v, str) else v


@pytest.fixture
def public_dns(monkeypatch):
    async def fake(host):
        return {"acme.io": ["93.184.216.34"], "www.acme.io": ["93.184.216.34"],
                "evil.io": ["169.254.169.254"], "inside.io": ["10.0.0.5"]}.get(host, [])
    monkeypatch.setattr(hr_contacts, "_resolve", fake)


def site(routes: dict):
    def handler(req: httpx.Request):
        key = f"{req.url.host}{req.url.path}".rstrip("/")
        if key in routes:
            body = routes[key]
            if isinstance(body, tuple):            # redirect
                return httpx.Response(body[0], headers={"location": body[1]})
            return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_emails_in_page_deobfuscates_and_skips_files():
    assert hr_contacts.emails_in_page(HOME + CAREERS) == [
        "info@acme.io", "press@acme.io", "no-reply@acme.io", "careers@acme.io", "meera.rao@acme.io", "jobs@recruitfirm.com"]


def test_scan_website_ranks_hiring_inbox_first(public_dns):
    client = site({"acme.io": HOME, "acme.io/careers": CAREERS, "acme.io/contact": (301, "/contact-us"),
                   "acme.io/contact-us": "<p>hr@acme.io</p>"})
    got = asyncio.run(hr_contacts.scan_website(client, "acme.io"))
    assert [c["email"] for c in got] == ["careers@acme.io", "hr@acme.io", "meera.rao@acme.io", "info@acme.io"]
    assert got[0]["source"] == "website" and got[0]["role"] == "Hiring inbox, on the company website (/careers)"
    assert got[1]["url"].endswith("/contact-us")                     # followed the redirect
    # other companies' addresses, press@ and no-reply@ are dropped


def test_scan_refuses_private_addresses(public_dns):
    client = site({"evil.io": "<p>hr@evil.io</p>", "acme.io": (302, "http://inside.io/")})
    assert asyncio.run(hr_contacts.scan_website(client, "evil.io")) == []
    assert asyncio.run(hr_contacts._fetch(client, "https://acme.io/")) is None    # redirect into a private network


TOMBA_HR = {"data": {"organization": {"website_url": "acme.io"}, "emails": [
    {"email": "anita@acme.io", "full_name": "Anita Shah", "position": "HR Business Partner", "department": "hr",
     "score": 88, "linkedin": "https://www.linkedin.com/in/anita"},
    {"email": "bob@acme.io", "full_name": "Bob", "position": "Recruiter", "department": "hr", "score": 95}]}}


def test_tomba_parsing_and_headers(monkeypatch):
    monkeypatch.setattr(settings, "tomba_key", "ta_k")
    monkeypatch.setattr(settings, "tomba_secret", "ts_s")
    seen = []

    def handler(req):
        seen.append((dict(req.url.params), req.headers.get("X-Tomba-Key"), req.headers.get("X-Tomba-Secret")))
        return httpx.Response(200, json=TOMBA_HR)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    found, dom = asyncio.run(hr_contacts._tomba(client, "acme.io", "Acme"))
    assert [c["email"] for c in found] == ["bob@acme.io", "anita@acme.io"] and dom == "acme.io"
    assert found[1]["name"] == "Anita Shah" and found[1]["confidence"] == 88 and found[1]["source"] == "tomba"
    assert seen[0] == ({"limit": "10", "domain": "acme.io", "department": "hr"}, "ta_k", "ts_s")


def test_tomba_without_department_filter_keeps_hr_people(monkeypatch):
    monkeypatch.setattr(settings, "tomba_key", "ta_k")
    monkeypatch.setattr(settings, "tomba_secret", "ts_s")

    def handler(req):
        if "department" in req.url.params:
            return httpx.Response(400, json={"errors": "bad department"})
        return httpx.Response(200, json={"data": {"emails": [
            {"email": "cto@acme.io", "position": "CTO", "department": "management", "score": 99},
            {"email": "careers@acme.io", "type": "generic", "score": 70},
            {"email": "z@acme.io", "position": "Talent Acquisition Specialist", "score": 60}]}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    found, _ = asyncio.run(hr_contacts._tomba(client, "acme.io", None))
    assert [c["email"] for c in found] == ["careers@acme.io", "z@acme.io"]


def test_order_website_then_hunter_then_tomba(monkeypatch, public_dns):
    monkeypatch.setattr(settings, "jobs_mock", False)
    monkeypatch.setattr(settings, "website_scan", True)
    monkeypatch.setattr(settings, "hunter_key", "hk")
    monkeypatch.setattr(settings, "tomba_key", "ta_k")
    monkeypatch.setattr(settings, "tomba_secret", "ts_s")
    calls = []

    def handler(req):
        host = req.url.host
        calls.append(host)
        if host == "api.hunter.io":
            return httpx.Response(429)                               # Hunter quota used up
        if host == "api.tomba.io":
            return httpx.Response(200, json=TOMBA_HR)
        if host == "acme.io" and req.url.path == "/careers":
            return httpx.Response(200, text=CAREERS, headers={"content-type": "text/html"})
        return httpx.Response(404)

    redis = FakeRedis()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    jd = JDProfile(title="ML Intern", company="Acme", company_website="https://acme.io/")
    res = asyncio.run(hr_contacts.find(jd, redis=redis, client=client))
    assert res["providers"] == ["posting", "website", "Tomba"]
    assert "quota" in res["errors"][0] and res["errors"][0].startswith("Hunter")
    assert [c["source"] for c in res["contacts"]] == ["website", "website", "tomba", "tomba"]
    assert res["paid_provider"] is True
    # cached: a second lookup makes no new web or API calls except retrying Hunter (errors aren't cached)
    n = len(calls)
    asyncio.run(hr_contacts.find(jd, redis=redis, client=client))
    assert calls[n:] == ["api.hunter.io"]


def test_tomba_not_asked_when_hunter_finds_people(monkeypatch):
    monkeypatch.setattr(settings, "jobs_mock", False)
    monkeypatch.setattr(settings, "website_scan", False)
    monkeypatch.setattr(settings, "hunter_key", "hk")
    monkeypatch.setattr(settings, "tomba_key", "ta_k")
    monkeypatch.setattr(settings, "tomba_secret", "ts_s")
    hosts = []

    def handler(req):
        hosts.append(req.url.host)
        return httpx.Response(200, json={"data": {"domain": "acme.io", "emails": [
            {"value": "ravi@acme.io", "first_name": "Ravi", "position": "HR Manager", "department": "hr", "confidence": 90}]}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    res = asyncio.run(hr_contacts.find(JDProfile(title="x", company="Acme", company_website="acme.io"), client=client))
    assert hosts == ["api.hunter.io"] and res["contacts"][0]["email"] == "ravi@acme.io"
