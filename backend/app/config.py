from __future__ import annotations

import os
from dataclasses import dataclass, field


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass
class Settings:
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    app_token: str = os.getenv("APP_TOKEN", "")          # required header for every API call
    default_user: str = os.getenv("DEFAULT_USER", "me")  # single-user today; real auth later
    # Browser origins allowed to call the API (the Vercel site). Comma-separated.
    cors_origins: list[str] = field(default_factory=lambda: _list("CORS_ORIGINS", "http://localhost:5173"))
    # Also allow this regex, e.g. Vercel preview URLs of this project.
    cors_origin_regex: str = os.getenv("CORS_ORIGIN_REGEX", r"https://jobpilot[a-z0-9-]*\.vercel\.app")

    # Requests per IP per hour that start LLM work (analyze/suggest). Protects your Groq quota
    # when the access key is built into the public web app.
    hourly_limit: int = int(os.getenv("HOURLY_LIMIT", "20"))

    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    # Ordered by preference. Each model has its own rate-limit budget on Groq.
    groq_models: list[str] = field(default_factory=lambda: _list(
        "GROQ_MODELS",
        # llama-3.3-70b-versatile, llama-3.1-8b-instant, qwen3-32b and llama-4-scout were
        # shut down by Groq in Jul/Aug 2026 (console.groq.com/docs/deprecations).
        "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b"))
    # Optional second provider used only when every Groq model is cooling down.
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_models: list[str] = field(default_factory=lambda: _list("GEMINI_MODELS", "gemini-2.5-flash"))

    llm_timeout: float = float(os.getenv("LLM_TIMEOUT", "60"))
    llm_cache_ttl: int = int(os.getenv("LLM_CACHE_TTL", "3600"))  # cached model output expires with the job
    worker_concurrency: int = int(os.getenv("WORKER_CONCURRENCY", "4"))

    latex_engine: str = os.getenv("LATEX_ENGINE", "pdflatex")  # pdflatex | tectonic
    compile_timeout: int = int(os.getenv("COMPILE_TIMEOUT", "25"))

    # ---- phase 2: similar jobs ----
    jsearch_key: str = os.getenv("JSEARCH_API_KEY", "")        # rapidapi.com/letscrape-6bRBa3QguO5/api/jsearch
    adzuna_id: str = os.getenv("ADZUNA_APP_ID", "")            # developer.adzuna.com
    adzuna_key: str = os.getenv("ADZUNA_APP_KEY", "")
    jobs_country: str = os.getenv("JOBS_COUNTRY", "in")
    jobs_default_location: str = os.getenv("JOBS_DEFAULT_LOCATION", "India")
    jobs_mock: bool = os.getenv("JOBS_MOCK", "") == "1"
    # LinkedIn's public (logged-out) job search pages. No account or login is used, but LinkedIn's
    # terms don't allow automated access and it may throttle the server's IP, so it's opt-in.
    linkedin_jobs: bool = os.getenv("LINKEDIN_JOBS", "") == "1"
    linkedin_details: int = int(os.getenv("LINKEDIN_DETAILS", "10"))   # job pages fetched for descriptions

    # ---- HR contacts ----
    hunter_key: str = os.getenv("HUNTER_API_KEY", "")         # hunter.io, free plan works
    tomba_key: str = os.getenv("TOMBA_API_KEY", "")           # tomba.io, free plan works (key starts ta_)
    tomba_secret: str = os.getenv("TOMBA_API_SECRET", "")     # (secret starts ts_)
    website_scan: bool = os.getenv("WEBSITE_SCAN", "1") != "0"   # read the company's own site for addresses

    # ---- phase 2: email via the Gmail API ----
    google_client_id: str = os.getenv("GOOGLE_CLIENT_ID", "")
    google_client_secret: str = os.getenv("GOOGLE_CLIENT_SECRET", "")
    gmail_refresh_token: str = os.getenv("GMAIL_REFRESH_TOKEN", "")
    gmail_sender_name: str = os.getenv("GMAIL_SENDER_NAME", "")
    email_daily_limit: int = int(os.getenv("EMAIL_DAILY_LIMIT", "15"))   # keeps you out of spam filters
    gmail_mock: bool = os.getenv("GMAIL_MOCK", "") == "1"

    # Second model pass that rewrites suggestions in the candidate's own voice (plain wording).
    humanize: bool = os.getenv("HUMANIZE", "1") != "0"

    llm_mock: bool = os.getenv("LLM_MOCK", "") == "1"  # offline demo / tests


settings = Settings()
