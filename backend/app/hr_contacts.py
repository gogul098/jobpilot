"""Find who to email about a job: HR, recruiters and hiring addresses.

Sources, best first:
1. The posting itself: people and emails the job description names (extracted in jd_extract).
2. The company's own website (free, no key): its home, careers, jobs, contact and about pages are
   read for published addresses such as careers@ or a named recruiter. Only addresses at the
   company's own domain are kept.
3. Hunter.io (HUNTER_API_KEY), then Tomba.io (TOMBA_API_KEY + TOMBA_API_SECRET): public HR / talent
   emails at the company's domain, each with a confidence score. Both have small free monthly
   quotas, so the second is only asked when the first finds nothing or fails, and results are
   cached for 7 days per company.
4. Common hiring inboxes (careers@, hr@, jobs@) at the company's domain, only when nothing real
   was found. These are guesses and are labelled so: an address that bounces hurts your Gmail
   reputation, so the user picks them deliberately.

Nothing here scrapes LinkedIn or guesses personal addresses.
"""
from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import logging
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx

from .config import settings
from .schemas import JDProfile

HUNTER_URL = "https://api.hunter.io/v2/domain-search"
TOMBA_URL = "https://api.tomba.io/v1/domain-search"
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


def _parse_tomba(data: dict, hr_only: bool) -> list[dict]:
    out = []
    for e in (data.get("data") or {}).get("emails") or []:
        email = e.get("email") or ""
        role = e.get("position") or ""
        dept = (e.get("department") or "").lower()
        local = email.split("@")[0].lower()
        hiring_box = bool(HIRING_LOCAL.match(local))
        if hr_only and not (HR_WORDS.search(dept) or dept == "hr" or HR_WORDS.search(role) or hiring_box):
            continue
        name = e.get("full_name") or " ".join(x for x in [e.get("first_name"), e.get("last_name")] if x)
        out.append({"email": email, "name": name or "", "role": role or ("Hiring inbox" if hiring_box else ""),
                    "source": "tomba", "confidence": e.get("score"), "linkedin": e.get("linkedin") or ""})
    return [o for o in out if EMAIL_RE.match(o["email"])]


async def _tomba(client: httpx.AsyncClient, domain: str | None, company: str | None) -> tuple[list[dict], str | None]:
    """Same idea as _hunter, through Tomba.io."""
    headers = {"X-Tomba-Key": settings.tomba_key, "X-Tomba-Secret": settings.tomba_secret}
    base = {"limit": 10, **({"domain": domain} if domain else {"company": company})}
    r = await client.get(TOMBA_URL, params={**base, "department": "hr"}, headers=headers)
    if r.status_code in (401, 403):
        raise RuntimeError("Tomba rejected the key or secret (check TOMBA_API_KEY and TOMBA_API_SECRET).")
    if r.status_code == 429:
        raise RuntimeError("Tomba's free limit is used up for now (5 searches a day, 25 a month).")
    found, resolved = [], domain
    if r.status_code == 200:
        data = r.json()
        found = _parse_tomba(data, hr_only=False)
        resolved = ((data.get("data") or {}).get("organization") or {}).get("website_url") or domain
    elif r.status_code != 400:      # 400: department filter not accepted, so search without it
        r.raise_for_status()
    if not found:
        r = await client.get(TOMBA_URL, params=base, headers=headers)
        if r.status_code == 200:
            data = r.json()
            found = _parse_tomba(data, hr_only=True)
            resolved = ((data.get("data") or {}).get("organization") or {}).get("website_url") or resolved
        elif r.status_code == 429:
            raise RuntimeError("Tomba's free limit is used up for now (5 searches a day, 25 a month).")
    found.sort(key=lambda o: -(o["confidence"] or 0))
    return found, domain_of(resolved) or domain


# ---------------- the company's own website ----------------

SCAN_PATHS = ("", "/careers", "/jobs", "/contact", "/contact-us", "/about", "/about-us", "/join-us")
HIRING_LOCAL = re.compile(r"^(careers?|jobs?|hr|hrd|recruit\w*|talent\w*|hiring|people|joinus|join|"
                          r"work(withus)?|apply|campus|internships?|resume|cv|placements?)$")
GENERAL_LOCAL = re.compile(r"^(info|contact|hello|hi|team|office|admin|enquir\w*|inquir\w*|connect|mail)$")
SKIP_LOCAL = re.compile(r"no-?reply|do-?not-?reply|privacy|abuse|security|dpo|gdpr|legal|unsubscribe|"
                        r"webmaster|postmaster|billing|invoice|accounts?|support|help|sales|press|media|example")
EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
FILE_EXT = re.compile(r"\.(png|jpe?g|gif|svg|webp|css|js|ico|woff2?)$", re.I)
MAX_PAGE = 1_500_000


async def _resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [i[4][0] for i in infos]


async def _public_host(host: str) -> bool:
    """Refuse hosts that resolve to private, loopback or link-local addresses: the domain comes
    from a pasted job description, so it must never reach the server's own network."""
    try:
        addrs = await _resolve(host)
    except (OSError, UnicodeError):
        return False
    return bool(addrs) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


async def _fetch(client: httpx.AsyncClient, url: str) -> tuple[str, str] | None:
    """GET a public page, following up to 3 redirects by hand so each hop is checked. -> (final url, html)"""
    for _ in range(4):
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname or not await _public_host(u.hostname):
            return None
        async with client.stream("GET", url, follow_redirects=False) as r:
            if r.is_redirect and r.headers.get("location"):
                url = urljoin(url, r.headers["location"])
                continue
            if r.status_code != 200 or "html" not in r.headers.get("content-type", "text/html"):
                return None
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_PAGE:
                    break
            return url, body.decode(r.encoding or "utf-8", "replace")
    return None


def emails_in_page(page: str) -> list[str]:
    """Addresses in a page: mailto links and plain text, including 'name [at] acme [dot] com'."""
    text = html.unescape(page)
    text = re.sub(r"\s*[\[\(\{]\s*at\s*[\]\)\}]\s*", "@", text, flags=re.I)
    text = re.sub(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*", ".", text, flags=re.I)
    found = re.findall(r"mailto:([^\"'?>\s]+)", text, re.I) + EMAIL_IN_TEXT.findall(text)
    out = []
    for e in found:
        e = e.strip().strip(".").lower()
        if EMAIL_RE.match(e) and not FILE_EXT.search(e) and e not in out:
            out.append(e)
    return out


def _same_company(email_domain: str, domain: str) -> bool:
    return email_domain == domain or email_domain.endswith("." + domain) or domain.endswith("." + email_domain)


def classify_site_emails(emails_by_page: dict[str, list[str]], domain: str) -> list[dict]:
    """Keep the company's own addresses, hiring inboxes first, then people, then general inboxes."""
    best: dict[str, tuple[int, dict]] = {}
    for page, emails in emails_by_page.items():
        path = urlparse(page).path.rstrip("/") or "/"
        for e in emails:
            local, _, edom = e.partition("@")
            if not _same_company(edom, domain) or SKIP_LOCAL.search(local):
                continue
            if HIRING_LOCAL.match(local):
                rank, role = 0, "Hiring inbox"
            elif GENERAL_LOCAL.match(local):
                rank, role = 2, "General inbox"
            else:
                rank, role = 1, "Person"
            item = {"email": e, "name": "", "role": f"{role}, on the company website ({path})", "source": "website",
                    "confidence": None, "linkedin": "", "url": page}
            if e not in best or rank < best[e][0]:
                best[e] = (rank, item)
    return [item for _, item in sorted(best.values(), key=lambda x: x[0])]


async def scan_website(client: httpx.AsyncClient, domain: str) -> list[dict]:
    sem = asyncio.Semaphore(3)
    hosts = [domain] if domain.startswith("www.") or domain.count(".") > 1 else [domain, "www." + domain]

    async def one(url: str):
        async with sem:
            try:
                return await asyncio.wait_for(_fetch(client, url), timeout=10)
            except (httpx.HTTPError, asyncio.TimeoutError, ValueError):
                return None

    pages: dict[str, list[str]] = {}
    for host in hosts:
        got = await asyncio.gather(*(one(f"https://{host}{p}") for p in SCAN_PATHS))
        for res in got:
            if res and res[0] not in pages:
                pages[res[0]] = emails_in_page(res[1])
        if any(got):
            break                       # the bare domain answered: no need to try www.
    return classify_site_emails(pages, domain)


# ---------------- putting it together ----------------

def _guesses(domain: str) -> list[dict]:
    return [{"email": f"{box}@{domain}", "name": "", "role": "Common hiring inbox (unverified guess, may bounce)",
             "source": "guess", "confidence": None, "linkedin": ""} for box in GENERIC_INBOXES]


def linkedin_people_search(company: str | None) -> str:
    """LinkedIn people search for recruiters at the company, for the user to open themselves."""
    from urllib.parse import urlencode
    q = f"{company} recruiter OR talent acquisition OR HR" if company else "recruiter"
    return "https://www.linkedin.com/search/results/people/?" + urlencode({"keywords": q})


async def _cached(redis, key: str, fn):
    if redis is not None:
        hit = await redis.get(key)
        if hit:
            return json.loads(hit)
    value = await fn()
    if redis is not None:
        await redis.set(key, json.dumps(value), ex=7 * 86400)
    return value


async def find(jd: JDProfile, redis=None, client: httpx.AsyncClient | None = None) -> dict:
    domain = company_domain(jd)
    paid = [("Hunter", bool(settings.hunter_key), _hunter),
            ("Tomba", bool(settings.tomba_key and settings.tomba_secret), _tomba)]
    result = {"company": jd.company, "domain": domain, "contacts": from_posting(jd), "providers": ["posting"],
              "errors": [], "linkedin_people": linkedin_people_search(jd.company),
              "paid_provider": any(on for _, on, _ in paid), "hunter": bool(settings.hunter_key)}

    if settings.jobs_mock:
        from .llm.mock import mock_contacts
        result["contacts"] += mock_contacts(jd, domain)
        result["providers"].append("mock")
    else:
        own = client is None
        client = client or httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0 (JobPilot contact finder)"})
        try:
            if domain and settings.website_scan:
                try:
                    site = await _cached(redis, "hrweb:" + domain, lambda: scan_website(client, domain))
                    result["contacts"] += site
                    result["providers"].append("website")
                except Exception as e:
                    logging.warning("website scan failed for %s: %s", domain, e)
            target = domain or (jd.company or "").strip().lower()
            for name, on, fn in paid:
                if not on or not target:
                    continue
                try:
                    found, resolved = await _cached(redis, f"hr:{name.lower()}:{target}",
                                                    lambda fn=fn: fn(client, domain, jd.company))
                except Exception as e:
                    result["errors"].append(f"{name}: {str(e)[:160]}")
                    continue
                result["providers"].append(name)
                result["contacts"] += found
                result["domain"] = result["domain"] or resolved
                if found:
                    break               # save the other service's free credits
        finally:
            if own:
                await client.aclose()
        if result["domain"] and not any(c["email"] for c in result["contacts"]):
            result["contacts"] += _guesses(result["domain"])

    seen, unique = set(), []
    for c in result["contacts"]:
        k = (c["email"] or c["name"]).lower()
        if k and k not in seen:
            seen.add(k)
            unique.append(c)
    result["contacts"] = unique[:15]
    return result
