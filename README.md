# JobPilot

Paste a job description, upload your **LaTeX** resume, and get:

1. The job broken into structured JSON: role, must-have and nice-to-have skills, eligibility, pay, red flags, what to prepare.
2. A deterministic **ATS score** (0–100) of your compiled PDF against that job, with reasons.
3. Suggested wording revisions. Every one is fact-checked, and you can edit or reject it.
4. A recompiled PDF. Only the accepted text changes inside your `.tex`; your template, macros and spacing stay byte-for-byte the same.

The LLM never sees or writes LaTeX.

## Flow

```
browser ──REST──► FastAPI ──enqueue──► Redis (arq queue + event log + LLM cache + rate-limit state)
   ▲                 │                         │
   └──── SSE ◄───────┘  (replays events, then live)   ▼
                                           worker(s)
                                     1 JD -> JSON          (Groq model router)
                                     2 .tex -> text blocks (mechanical, offsets kept)
                                     3 compile original    (sandboxed LaTeX)
                                     4 ATS score           (deterministic, no LLM)
                                     5 revisions JSON      (Groq model router)
                                     6 fact-check guard    (rejects invented facts)
                    user picks/edits revisions
                                     7 paste text back into .tex -> compile -> re-score
```

### Model router (`app/llm/router.py`)
- One Groq key, several models (`GROQ_MODELS`), tried in order. On Groq, each model has its own requests-per-minute and tokens-per-day budget.
- `x-ratelimit-*` headers and 429 `retry-after` put a model on cooldown in Redis, which every worker shares.
- Model output must be valid JSON that passes the pydantic schema (`app/schemas.py`). Otherwise the next model is tried.
- Identical requests are served from cache (`LLM_CACHE_TTL`).
- If every model is cooling down, the job is re-queued (`arq.Retry`) rather than failed. Optionally, Gemini acts as a last-resort provider.
- Don't use extra Groq accounts to get more quota: Groq's terms forbid it. For more headroom, use the paid Developer tier.

### Context files (`app/llm/context/*.md`)
Each task's instructions and exact output JSON live in a markdown file that is sent as the system prompt. Edit the prompt there, not in code.

### LaTeX engine (`app/latex/`)
- `extract.py` finds `\item` bullets in list environments, `\resumeItem{}` / `\cvitem{}` style macros, and the Summary paragraph. It records exact source offsets and converts each block to plain text. Comments are ignored. The model never rewrites the Skills section.
- `skills.py` adds skills **you ticked** to the end of a Skills line, and nothing else:
  - It reads Jake's `\textbf{Languages}{: ...}`, `\textbf{Tools:} ... \\`, Awesome-CV `\cvskill{}{}` and plain `\item a, b, c` lists.
  - The model suggests a line; otherwise it picks by type: languages, ML, data, web, tools. You can change the line before applying.
  - Skills already listed are skipped.
- `apply.py` escapes `& % $ # _ { } ~ ^ \`, re-applies `\textbf{}` to terms that were bold, and splices the new text into the recorded span, last block first.
- `compile.py`:
  - Runs pdflatex `-no-shell-escape` with paranoid file access (TeX Live is preinstalled in the image, so nothing downloads at runtime). Tectonic `--untrusted` is optional via `LATEX_ENGINE=tectonic`.
  - Blocks `\write18`, `\openin`/`\openout`, absolute and `..` inputs, `\directlua` and `\catcode`.
  - Has a timeout and a size limit.
  - In production, run the worker in its own container.

### ATS score (`app/ats/score.py`)
| Component | Max | Measured from |
|---|---|---|
| Parseability | 30 | Compiled PDF: text layer, email and phone at top, column layout, images, unreadable glyphs |
| Keywords | 35 | JD hard skills (must ×2, nice ×1) plus JD phrases (×0.5), synonym-aware; a term found only in the Skills list earns 70% |
| Sections | 10 | Standard Education, Skills and Experience/Projects headings; dates |
| Bullets | 15 | Action verb, contains a number, 1–2 lines, no first person |
| Length | 10 | Page count, word count, repeated words |

Real ATSs don't publish a score. They parse your PDF and recruiters search the fields. This score is a proxy for exactly those two things, and it is reproducible.

### Rewrites that actually improve the line
- `context/revise.md`:
  - The summary is rewritten from scratch as a 2–3 sentence pitch for the role.
  - Bullets get what was done, how and the result, with each job term inside the sentence where it explains the work.
  - At most 2 new job terms per bullet.
- `guard.check_style` throws out lazy rewrites: job keywords tacked onto the end of the original sentence ("..., using Docker"), a trailing list of keywords, or more than 2 new job terms in one bullet (4 in the summary).
- `guard.check_context` blocks a tool being added to a project whose heading (its tech stack) doesn't list it.
- Each job term goes into at most 2 bullets; a skill you confirmed goes into at most 1, plus your Skills section.

### Humanizer (`app/humanize.py`, `context/humanize.md`)
- **Phrase clean-up:** on by default, no model involved. It replaces stock phrases such as leveraged, utilized, spearheaded, seamlessly, "in order to", "played a key role" and em dashes with plain wording. It never touches numbers or tools.
- **Your voice:** a second model pass rewrites the surviving lines to match the style of your original bullets, varying rhythm and opening verbs.
- Every reworded line goes through the fact check again. A line that loses a fact or a job keyword falls back to the draft.
- Lines that still contain stock phrases are flagged in the UI.
- `HUMANIZE=0` turns off the model pass; the phrase clean-up still runs.
- No tool can promise what a given AI detector will say: they disagree with each other and also flag human writing. The goal is wording that sounds like you.

### Fact-check guard (`app/guard.py`)
A revision is rejected if it does any of these:
- adds a number that isn't in your resume
- names a JD skill your resume doesn't show
- adds a new tool-like term (CamelCase, ALLCAPS or digits)
- contains LaTeX
- grows past 135% of the original length

## Nothing is kept

Your `.tex` file, PDFs and analysis go to a temporary folder (`$TMP_DIR/<user>/<job>/`, default `/tmp/jobpilot`). A job's folder is deleted:
- when you click **Done, delete my files**,
- when you start a new analysis,
- or automatically one hour after last use (`JOB_TTL`). A cleanup task in the worker sweeps every 5 minutes.

Cached model output and progress events in Redis expire on their own, after 1 h and 2 h. In docker-compose the temp folder is an in-memory (tmpfs) volume that the API and the worker share.

## Run locally

```bash
cp .env.example .env              # add GROQ_API_KEY and APP_TOKEN
docker compose up --build         # http://localhost:8000
```

Without Docker you need Redis, Python 3.11+ and pdflatex or tectonic:
```bash
cd backend && pip install -r requirements.txt
redis-server &                                       # or set REDIS_URL
LATEX_ENGINE=pdflatex arq app.worker.WorkerSettings &
LATEX_ENGINE=pdflatex uvicorn app.main:app --port 8000
LATEX_ENGINE=pdflatex pytest -q                      # engine tests
```
`LLM_MOCK=1` runs everything offline with a fake model.

## Web app on Vercel

The website lives in `web/` (Vite + React, neo-brutalist design). It calls the Render API.

1. On vercel.com: **Add New → Project**, import **gogul098/jobpilot**.
2. Set **Root Directory** to `web`. Vercel detects Vite automatically.
3. Under **Environment Variables**, add `VITE_API_URL` = your Render URL, e.g. `https://jobpilot-xxxx.onrender.com` (no trailing slash).
4. Deploy. Then copy the Vercel URL (e.g. `https://jobpilot.vercel.app`) into Render → jobpilot → Environment → `CORS_ORIGINS`, and save.
   Preview deployments named `jobpilot-*.vercel.app` are already allowed by `CORS_ORIGIN_REGEX`.
5. Access key, pick one:
   - **Automatic (no typing):** add `VITE_APP_TOKEN` in Vercel with the same value as `APP_TOKEN` in Render, then redeploy. The key box disappears. The key is then visible in the site's JavaScript, so anyone with the URL can use the app; `HOURLY_LIMIT` (default 20 analyses per IP per hour) protects your Groq quota.
   - **Private:** leave `VITE_APP_TOKEN` empty and open `https://your-site.vercel.app/?key=YOUR_APP_TOKEN` once per browser. The key is saved and removed from the address bar.

Local dev: `cd web && npm install && npm run dev`. `/api` is proxied to `http://localhost:8000`, so no CORS setup is needed.

## Deploy the API on Render (free)

`render.yaml` is a Render Blueprint. It creates:
- **jobpilot**: one Docker web service that runs the API and the queue worker together (`start.sh`). Render's free plan has no background workers and no shared disk, so both run in one container. The worker restarts by itself if it ever crashes.
- **jobpilot-redis**: a free Render Key Value (Redis) instance for the queue, progress events, the short-lived LLM cache and rate-limit state. No files are stored there.

Steps:
1. Push this folder to a GitHub repo.
2. Render dashboard → **New → Blueprint** → pick the repo → **Apply**.
3. When asked, paste your `GROQ_API_KEY`. `GEMINI_API_KEY` is optional, so leave it empty if you don't have one.
4. After the deploy finishes, open **jobpilot → Environment**, copy the generated `APP_TOKEN`, open the site and paste it into **Access token**.

Free-tier notes:
- The service sleeps after about 15 minutes idle, so the first visit takes 30–60 s to wake.
- The first build takes several minutes, because it installs TeX Live into the image.
- 512 MB RAM, so `WORKER_CONCURRENCY` is 2.
- Free Key Value doesn't persist across restarts. That only clears the queue and the cache.
- For something always on, move the service to the Starter plan, or use Upstash Redis and point `REDIS_URL` to it.

Local Docker uses `docker compose up` (separate API and worker containers, Redis with persistence).

## PDF resumes
You can upload a PDF instead of a `.tex`. JobPilot turns it into an editable LaTeX resume, then everything else works the same.
1. `pdf_import.read_pdf` (PyMuPDF) reads the text with layout marks (name, headings, bold lines, bullets) and the PDF's links. Bullet glyphs from Word and Canva exports, including Word's private-use symbols, are normalised.
2. The `pdf_to_resume` model task (`context/pdf_to_resume.md`) sorts the text into sections and entries, copying it word for word. It only rejoins wrapped lines, and writes no LaTeX.
3. `render_jake` writes the LaTeX in Jake's template, escaping every string. The result always compiles and can't contain unsafe commands.
4. `fidelity` compares the result with the PDF. The page shows how much of the PDF's wording was kept, any number that isn't in the PDF, and a download of the converted `.tex` to check once or open in Overleaf.
- Scanned (image-only) or password-protected PDFs are refused with a clear message. The limit is 5 MB.
- **Best jobs for your resume** reads a PDF's text directly, with no conversion.

## Supported resume templates
Jake's Resume (`\resumeItem`), plain `itemize`/`enumerate` resumes, Awesome-CV (`\cvitem`), or any text PDF (see above). For a custom bullet macro, add its name to `BULLET_MACROS` in `app/latex/extract.py`.

## Multi-user later
- `current_user()` in `main.py` is the only auth hook. Swap the shared token for a Clerk or Supabase JWT.
- Temp files are already per-user (`$TMP_DIR/<user>/<job>/`).
- Add per-user rate limits in Redis before opening sign-ups.


## Phase 2: apply

After an analysis, the **Apply** section has two parts.

**Email HR.**
- **Find HR contacts** lists who to write to, best first:
  1. people and addresses named in the posting;
  2. addresses published on the company's own website (home, careers, jobs, contact and about pages). Free, no key needed;
  3. HR, talent-acquisition and hiring-inbox emails from Hunter.io, then Tomba.io, each with a confidence score (needs a free key);
  4. only when nothing real turned up: the common inboxes `careers@`, `hr@` and `jobs@` at the company's domain, labelled as unverified guesses.
- Click a contact to fill **To** and the greeting name. **Recruiters on LinkedIn** opens a LinkedIn people search for that company, for you to browse yourself.
- The model writes a 120–200 word email for this job.
- It features your two most relevant projects with their GitHub links, all taken from your resume's project headings.
- You edit the text, choose the tailored or the original PDF, and click **Send**. The email goes from your own Gmail with the resume attached.
- Any number or link that isn't in your resume is flagged before you send.
- Sending is capped at `EMAIL_DAILY_LIMIT` per day (default 15), so Gmail doesn't flag you as spam.
- Without a Gmail connection, **Open in Gmail** opens a pre-filled draft, and you attach the PDF yourself.

**Similar jobs.**
- JobPilot searches the configured job sources (JSearch, Adzuna, LinkedIn) and ranks each result by how much of its skill list your resume shows.
- Each result links to the job, and to LinkedIn when the posting is there. **On LinkedIn** filters the list to LinkedIn postings.
- **Tailor resume for this** loads that job into step 1.
- **I applied** adds it to **Your applications**, a tracker saved in your browser.
- JobPilot never logs in to LinkedIn or submits applications: LinkedIn bans accounts that use bots. You click submit.

**Best jobs for your resume.** No job description needed.
- Drop in your `.tex` and click **Find my best jobs**. The model reads your resume and picks 3–5 roles you fit, at your level. For example, a student gets intern and entry-level titles, never Senior.
- Each role is searched in the place you type (default: from your resume, then `JOBS_DEFAULT_LOCATION`), optionally remote only.
- Results are merged, de-duplicated and ranked by how much of each job your resume shows. For a student or junior resume, senior titles and asks of 3+ years are marked and moved down.
- Each role also has a **See on LinkedIn** search with the right experience-level filter.
- If you've already scored a job, your analysed resume is reused. Otherwise the resume is uploaded only for this search and deleted as soon as the results are in.

### Job search setup (optional)
- **JSearch (recommended):** it aggregates Google for Jobs, which includes LinkedIn, Naukri, Indeed and company sites.
  1. Subscribe to the free Basic plan of "JSearch" on rapidapi.com.
  2. Copy your RapidAPI key into `JSEARCH_API_KEY` in Render.
  - The free tier has a small monthly quota, so searches are cached for 6 hours.
- **Adzuna:** free and official. Create an app at developer.adzuna.com and set `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`.
- **LinkedIn jobs:** set `LINKEDIN_JOBS=1` to also search LinkedIn's public job pages, the ones anyone can see without logging in.
  - JobPilot reads the search results, then opens up to `LINKEDIN_DETAILS` (default 10) job pages for their descriptions, three at a time.
  - No LinkedIn account or cookie is used, so your account is never at risk.
  - LinkedIn's terms don't allow automated access, and LinkedIn can throttle the server's IP. That's why it's off by default.
  - If LinkedIn throttles the server, the other sources still work and the UI says so.
  - Results are cached for 6 hours.
- With none set, only the **Search on LinkedIn** buttons work. They open a LinkedIn search for similar roles posted in the past week.

### HR contacts setup (optional)
- **Company website** (on by default, free): JobPilot reads up to 8 pages of the company's site (home, `/careers`, `/jobs`, `/contact`, `/about` ...).
  - It keeps only addresses at the company's own domain: hiring inboxes first, then people, then general inboxes like `info@`. It skips `no-reply@`, `press@`, `support@` and similar.
  - It only connects to public websites (never private or internal network addresses) and checks every redirect.
  - Results are cached for 7 days. `WEBSITE_SCAN=0` turns it off.
- **Hunter.io:** create a free account, copy the key from **API → API keys**, and set `HUNTER_API_KEY`.
- **Tomba.io:** create a free account, copy the key (`ta_...`) and secret (`ts_...`) from **API keys**, and set `TOMBA_API_KEY` and `TOMBA_API_SECRET`.
  - The free plan is about 25 searches a month and 5 a day.
- With both keys set, Hunter is asked first, and Tomba only when Hunter finds no one or its quota is used up. That way the two free plans add up.
  - Each company costs one or two searches: first the HR department, then, if that's empty, recruiter titles.
  - Results are cached for 7 days per company.
- JobPilot reads the company domain from the posting's website, apply email or contacts. When there's none, the paid services are asked by company name and the website scan is skipped.

### Email setup (one time, about 10 minutes)
JobPilot uses the Gmail API with only the `gmail.send` permission: it can send as you, but it can't read your mail.
1. Open console.cloud.google.com and create a project, e.g. "JobPilot".
2. Go to **APIs & Services → Library → Gmail API → Enable**.
3. Go to **OAuth consent screen**, choose External, fill in the app name and your email. Under **Test users**, add your own Gmail address. Leave it in Testing mode.
4. Go to **Credentials → Create credentials → OAuth client ID**, application type **Desktop app**. Copy the client ID and secret.
5. On your computer, from the `backend` folder:
   ```bash
   GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=... python -m app.gmail_auth
   ```
   Sign in, allow access, and the terminal prints a refresh token.
6. In Render → jobpilot → Environment, set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GMAIL_REFRESH_TOKEN`.

Google expires refresh tokens for apps in Testing mode after 7 days. When sending says the sign-in expired, run step 5 again. Publishing the app removes that limit, but needs Google's verification for public users.

For offline demos: `JOBS_MOCK=1` and `GMAIL_MOCK=1` fake the job search, HR contacts and sending.
