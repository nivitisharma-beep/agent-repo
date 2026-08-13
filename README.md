# AI Job Agent

Upload your resume once. Upload a spreadsheet of jobs. Get a personalised application email for every row, reviewed by an AI critic, delivered as **Gmail drafts** you send yourself.

Nothing is ever sent automatically.

---

## Contents

- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Project structure](#project-structure)
- [Installation](#installation)
- [Environment variables](#environment-variables)
- [LLM provider setup](#llm-provider-setup)
- [Google Cloud / Gmail setup](#google-cloud--gmail-setup)
- [Running the application](#running-the-application)
- [Using it](#using-it)
- [The Excel format](#the-excel-format)
- [How factual accuracy is enforced](#how-factual-accuracy-is-enforced)
- [Database](#database)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)
- [Security notes](#security-notes)
- [Extending it](#extending-it)

---

## What it does

**First time only**

```
Upload resume (.pdf/.docx) → extract text → LLM structures it
    → you review and edit → saved to SQLite
```

**Every time after that**

```
Upload jobs.xlsx → validate columns → preview → process each row:

    job analysis → company analysis → resume matching
        → email writing → AI critique → (revise if rejected)

  → results dashboard → edit anything → create Gmail drafts
  → you press send in Gmail → download processed .xlsx
```

Your profile is parsed **once** and reused for every application. Only the job- and company-specific work runs per row, which is what keeps a 50-row batch affordable.

---

## Architecture

```
┌─────────────────────────── Streamlit UI ───────────────────────────┐
│  Profile │ Bulk Applications │ Quick Application │ Applications │  │
│                        Gmail │ Settings                            │
└────────────────────────────────┬───────────────────────────────────┘
                                 │
┌────────────────────────────────▼───────────────────────────────────┐
│                          Services layer                            │
│  resume_parser  excel_parser  batch  gmail_service  excel_export   │
│  profile_extractor  company_research  database  llm                │
└────────────────────────────────┬───────────────────────────────────┘
                                 │
┌────────────────────────────────▼───────────────────────────────────┐
│                       LangGraph pipeline                           │
│                                                                    │
│   START → analyze_job → research_company → match_resume            │
│                                              │                     │
│                          ┌───────────────────▼──────────┐          │
│                          │        write_email           │◄───┐     │
│                          └───────────────┬──────────────┘    │     │
│                                          ▼                   │     │
│                          ┌──────────────────────────────┐    │     │
│                          │       critique_email         │    │     │
│                          └───────────────┬──────────────┘    │     │
│                                          │                   │     │
│                       approved? ──NO──► prepare_revision ────┘     │
│                            │            (max MAX_REVISIONS)        │
│                           YES                                      │
│                            ▼                                       │
│                           END                                      │
└────────────────────────────────┬───────────────────────────────────┘
                                 │
                    SQLite (SQLAlchemy ORM) + Gmail API
```

**Typed state.** Every node reads and writes `ApplicationState`, a `TypedDict`. Each spreadsheet row gets its own fresh state object, which is the mechanism that guarantees one company's context can never leak into another company's email. There is a test for exactly this (`test_company_context_never_leaks_between_rows`).

**Failure containment.** A node that fails sets `status="Failed"` and the graph routes straight to `END`. The batch runner catches everything per row, so one bad row never stops the other 49, and failed rows can be retried on their own.

**Provider independence.** All model access goes through `app/services/llm.py`. Point `OPENAI_BASE_URL` at any OpenAI-compatible endpoint — OpenAI, Groq, Together, OpenRouter, Ollama, vLLM — and nothing else changes.

**Rate limiting.** A shared sliding-window token budget (`LLM_TOKENS_PER_MINUTE`) makes every worker thread wait for allowance before sending, rather than firing requests and collecting 429s. When a limit is hit anyway, the retry honours the provider's own suggested wait — Groq's "please try again in 3.63s" is parsed and obeyed — falling back to exponential backoff only when no hint is given.

**Structured output everywhere.** Every LLM call is validated against a Pydantic model. If the model returns malformed JSON, the client re-prompts it with the validation error once before giving up. No regex parsing of prose.

---

## Project structure

```
ai-job-agent/
├── app/
│   ├── main.py                    Streamlit entry point + sidebar nav
│   ├── config.py                  env-driven settings, prompt loader
│   │
│   ├── agents/
│   │   ├── state.py               ApplicationState TypedDict
│   │   ├── graph.py               LangGraph assembly + run_application()
│   │   ├── job_analyzer.py        JD → structured requirements
│   │   ├── company_researcher.py  company context (grounded or not)
│   │   ├── resume_matcher.py      explainable 0–100 fit score
│   │   ├── email_writer.py        drafts + revises
│   │   └── email_critic.py        7-axis review + rule checks
│   │
│   ├── services/
│   │   ├── llm.py                 provider-agnostic client, retries, repair
│   │   ├── database.py            engine, sessions, repository functions
│   │   ├── resume_parser.py       PDF (PyMuPDF) + DOCX (python-docx)
│   │   ├── profile_extractor.py   resume text → CandidateProfile
│   │   ├── excel_parser.py        fuzzy headers, validation, dedupe
│   │   ├── excel_export.py        processed .xlsx + blank template
│   │   ├── batch.py               bounded concurrency, retry-failed
│   │   ├── gmail_service.py       OAuth + draft creation
│   │   └── company_research.py    optional web fetching
│   │
│   ├── models/
│   │   ├── candidate.py           CandidateProfile (Pydantic)
│   │   ├── schemas.py             all agent I/O schemas
│   │   └── db.py                  SQLAlchemy ORM
│   │
│   ├── prompts/                   6 editable .txt prompt files
│   └── ui/                        6 Streamlit pages + common.py
│
├── tests/                         73 tests, no network calls
├── data/                          SQLite db + stored resumes (gitignored)
├── .env.example
├── requirements.txt
├── run.py
└── README.md
```

---

## Installation

Requires **Python 3.10+** (developed and tested on 3.12).

```bash
git clone <your-repo-url>
cd ai-job-agent

python -m venv .venv

# macOS / Linux
source .venv/bin/activate

# Windows (PowerShell)
.venv\Scripts\Activate.ps1

# Windows (cmd)
.venv\Scripts\activate.bat

pip install -r requirements.txt
```

Then create your config file:

```bash
cp .env.example .env      # Windows: copy .env.example .env
```

Open `.env` and fill it in as described below.

---

## Environment variables

| Variable | Required | Default | Notes |
|---|---|---|---|
| `OPENAI_API_KEY` | **yes** | — | Nothing generates without it |
| `OPENAI_BASE_URL` | no | `https://api.openai.com/v1` | Any OpenAI-compatible endpoint |
| `LLM_MODEL` | no | `gpt-4o-mini` | Must match your provider's naming |
| `LLM_TEMPERATURE` | no | `0.4` | Analysis nodes override to 0.0–0.1 |
| `LLM_TIMEOUT` | no | `90` | Seconds per request |
| `LLM_MAX_RETRIES` | no | `6` | Honours the provider's suggested wait when given |
| `LLM_TOKENS_PER_MINUTE` | no | `0` | Shared token budget; `0` disables. Set below your provider's TPM |
| `LLM_REPLY_TOKEN_ESTIMATE` | no | `500` | Budget reserved for the reply |
| `RESUME_SNIPPET_CHARS` | no | `4000` | Resume text pasted into the writer prompt |
| `JOB_DESCRIPTION_CHARS` | no | `8000` | JD text pasted into the analyser prompt |
| `GOOGLE_CLIENT_ID` | for Gmail | — | From Google Cloud |
| `GOOGLE_CLIENT_SECRET` | for Gmail | — | From Google Cloud |
| `GOOGLE_REDIRECT_URI` | for Gmail | `http://localhost:8501/` | Must match Google Cloud **exactly** |
| `DATABASE_URL` | no | `sqlite:///data/app.db` | Swap for a Postgres URL to migrate |
| `MAX_CONCURRENT_APPLICATIONS` | no | `3` | Lower it if you hit rate limits |
| `MAX_REVISIONS` | no | `2` | Hard cap on the critic loop |
| `CRITIC_APPROVAL_THRESHOLD` | no | `7` | Minimum score per axis, 0–10 |
| `EMAIL_MIN_WORDS` / `EMAIL_MAX_WORDS` | no | `100` / `400` | Enforced by a rule check |
| `ENABLE_WEB_RESEARCH` | no | `false` | Keep off for large batches |
| `WEB_RESEARCH_TIMEOUT` | no | `10` | Seconds per page fetch |

The app runs without Google credentials — you just can't create drafts until you add them.

---

## LLM provider setup

**OpenAI** (default)

1. Get a key at <https://platform.openai.com/api-keys>
2. `OPENAI_API_KEY=sk-...`
3. `LLM_MODEL=gpt-4o-mini` is a good cost/quality balance. Use `gpt-4o` for noticeably better email prose.

**Anything else** — set the base URL and a model name your provider recognises:

```ini
# Groq
OPENAI_BASE_URL=https://api.groq.com/openai/v1
LLM_MODEL=llama-3.3-70b-versatile

# OpenRouter
OPENAI_BASE_URL=https://openrouter.ai/api/v1
LLM_MODEL=anthropic/claude-3.5-sonnet

# Local Ollama
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_API_KEY=ollama
LLM_MODEL=llama3.1:8b
```

If a provider rejects JSON mode, the client detects it and falls back to prompt-enforced JSON automatically. Small local models produce noticeably weaker emails — the pipeline works, but the critic will reject more often.

---

## Google Cloud / Gmail setup

This is the fiddliest part. Follow it exactly; the redirect URI in particular must match character for character.

### 1. Create a project

Go to <https://console.cloud.google.com/>, click the project dropdown → **New Project**. Name it anything (e.g. `ai-job-agent`) and create it. Make sure it's selected afterwards.

### 2. Enable the Gmail API

**APIs & Services → Library** → search "Gmail API" → **Enable**.

### 3. Configure the OAuth consent screen

**APIs & Services → OAuth consent screen**

- User type: **External** (unless you have a Google Workspace org, in which case Internal is simpler)
- App name: `AI Job Agent`
- User support email and developer contact: your email
- **Scopes**: click *Add or remove scopes*, then filter for and select:
  ```
  https://www.googleapis.com/auth/gmail.compose
  ```
  This is the narrowest scope that allows creating drafts. It does **not** grant inbox read access.
- **Test users**: add your own Gmail address. While the app is in *Testing* mode only listed test users can authorise it — that's fine for personal use, and it means you never need Google verification.

### 4. Create OAuth credentials

**APIs & Services → Credentials → Create Credentials → OAuth client ID**

- Application type: **Web application**
- Name: `AI Job Agent Web`
- Under **Authorised redirect URIs**, click *Add URI* and enter exactly:
  ```
  http://localhost:8501/
  ```
  Include the trailing slash. If you run on a different port, use that port here and in `.env`.
- Create, then copy the **Client ID** and **Client secret**.

### 5. Put them in `.env`

```ini
GOOGLE_CLIENT_ID=1234567890-abcdefg.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=GOCSPX-your-secret-here
GOOGLE_REDIRECT_URI=http://localhost:8501/
```

Restart the app after editing `.env`.

### 6. Connect

Open the **Gmail** page → **Connect Gmail** → sign in → grant permission. Google returns you to the app, which exchanges the code for a token and stores it in the local database. Use **Send a test draft to myself** to confirm it works.

> **Optional desktop fallback.** If the redirect flow gives you trouble, create a second OAuth client of type **Desktop app** with `http://localhost:8765/` registered, and use *Connect via local server* on the Gmail page. This only works when the app runs on your own machine.

---

## Running the application

```bash
streamlit run app/main.py
```

or

```bash
python run.py            # adds a few friendly pre-flight checks
python run.py --port 8600
```

Open <http://localhost:8501>.

---

## Using it

**1. Profile** — upload your resume, click *Extract profile*. Review every field; the parser leaves blanks rather than guessing, so fill in anything it missed. Save.

**2. Bulk Applications** — download the template if you want the exact column layout, fill it with your jobs, upload it, click *Validate spreadsheet*. You'll see detected columns, duplicates, blank rows and a cost estimate before anything runs. Then *Process N applications*.

**3. Review** — the results table shows match score, status and any error per row. Open any row in the inspector to read the email, see the skill-by-skill match breakdown, and read the critic's scores and objections. Edit anything.

**4. Create Gmail drafts** — choose whether to include rows without a recipient address and whether to skip anything flagged *Needs Review*. Drafts appear in your Gmail drafts folder with your resume attached.

**5. Send** — from Gmail, yourself, after reading them.

**6. Download** — grab `applications_processed.xlsx` for your records.

The **Quick Application** page does the same thing for one company via a form. **Applications** is the permanent tracker, where you can update status as you hear back (Interview, Rejected, Offer, ...).

---

## The Excel format

**Required columns** — the app refuses to process without these:

| Company Name | Job Description | Company Description |
|---|---|---|

**Optional** — used when present: `Job Title`, `Name`, `Email`, `Company URL`, `Job URL`, `Location`, `Additional Context`.

**Contact columns.** A recruiter's name and email are picked up from plain `Name` and `Email` headers, as well as `HR Name`, `Recruiter Name`, `Contact Person`, `POC`, `Email ID`, `Mail ID`, `HR Email` and similar. When a name is present the email opens `Hi Priya,` using the first name only; when it isn't, it opens `Hi there,`. The critic verifies the greeting matches the supplied name and flags it if the model addresses the wrong person.

Contact cells get cleaned before use: titles (`Mr.`, `Dr`), parentheticals (`Priya Sharma (HR)`), trailing roles (`Priya Sharma - Talent Partner`), `ALL CAPS`, and `Priya Sharma <priya@acme.com>` in either column all resolve correctly. Placeholders (`N/A`, `-`, `TBD`, `unknown`) and bare job titles (`HR`, `Hiring Manager`) resolve to *empty*, so the email falls back to a neutral greeting rather than opening with `Hi Hiring Manager,`.

**Header matching is fuzzy.** All of these resolve to Company Name: `Company`, `Company Name`, `Organisation`, `Organization Name`, `Employer`. All of these resolve to Job Description: `JD`, `Job Description`, `Role Description`, `Job Description/Responsibilities`. Case, punctuation and underscores are ignored, and the header row doesn't have to be row 1 — the parser scans the first 10 rows for whichever looks most like headers.

Assignment is done globally rather than header-by-header, so ambiguous headers resolve sensibly in context. With both `Company Name` and `Name` present, the former claims the company column and `Name` becomes the recruiter. With only `Name` and no other company column, it is reclaimed as the company name so the sheet still validates.

**Missing job titles** are inferred from the job description by the LLM and marked `Inferred by AI` in the export, so you can tell them apart from the ones you supplied.

**Missing recruiter emails** are shown as `Not specified`. The app will **never** invent `hr@company.com`, `careers@company.com` or similar. You can add an address — and a recruiter name — in the inspector, or create the draft with a blank `To:` and fill it in inside Gmail. Editing the name there affects future regenerations; it does not rewrite an already-generated email.

**Duplicates** (same company + job title) are detected and skipped by default; you can opt to process them.

---

## How factual accuracy is enforced

Four independent layers, because prompting alone is not enough:

1. **Prompt-level constraints.** Every prompt names its permitted sources and explicitly forbids inventing experience, technologies, metrics, employment history or relationships. The resume parser is told that an empty field is the correct answer when something isn't in the resume.

2. **Structural grounding.** After parsing, the pipeline works from the validated `CandidateProfile`, not raw text. When no company description is supplied, `CompanyResearch.grounded` is set to `False` and the writer is instructed to skip company-specific claims entirely rather than fill the gap.

3. **Deterministic rule checks** in the critic, in Python, before the LLM sees anything: banned phrases ("I hope this email finds you well", "cutting-edge", "leverage", ...), word count outside the target range, unfilled `[placeholders]`, a greeting that invents a recipient name that was never supplied, and emails that never name the company.

4. **Enforced approval logic.** The critic's `approved` flag is recomputed in Python, not trusted from the model. Approval requires an empty `unsupported_claims` list, factual accuracy ≥ 8, hallucination safety ≥ 8, every other axis ≥ threshold, and zero rule-check failures. Anything else is surfaced to you as *Needs Review* rather than quietly passed.

Rejected drafts go back to the writer with the specific objections attached, up to `MAX_REVISIONS` times. The loop cannot run forever.

---

## Database

SQLite by default, at `data/app.db`. Tables are created automatically on first run.

```
CandidateProfile ──┬── Resume          (labelled, so multiple versions fit later)
                   └── Application ──── EmailDraft
OAuthCredential                          (token JSON only, never a password)
```

Structured payloads (job analysis, match, critique) are stored as JSON text columns, so the Pydantic schemas can evolve without migrations.

Columns added after the first release are applied on startup by a small additive migration in `init_db()`. It only ever runs `ALTER TABLE ... ADD COLUMN`, so upgrading over an existing `data/app.db` preserves your data.

**Migrating to Postgres** — no code changes, no SQLite-specific types are used:

```ini
DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/jobagent
```

(`pip install psycopg[binary]` first.)

---

## Testing

```bash
pytest -q                       # all 166 tests
pytest tests/test_pipeline.py -v
```

No test makes a network call, and **no test can send an email** — the Gmail suite asserts that `messages().send()` is never invoked during draft creation.

Coverage: resume parsing (PDF, DOCX, tables, corrupt files, scanned-image detection), Excel parsing (fuzzy headers, offset header rows, duplicates, blank rows, invalid emails), recruiter contact handling (bare `Name`/`Email` headers, company-vs-person disambiguation, title and role stripping, placeholder rejection, greeting correctness), schema validation and clamping, JSON extraction from messy model output, database CRUD and cascades, Gmail message construction and error translation, and full pipeline runs against a stubbed LLM including the revision loop, the revision budget, failure containment, batch ordering and cross-row isolation.

---

## Troubleshooting

**"No LLM API key found"** — `.env` is missing, in the wrong directory (it belongs next to `requirements.txt`), or the app wasn't restarted after editing it.

**`redirect_uri_mismatch` from Google** — `GOOGLE_REDIRECT_URI` and the URI in Google Cloud differ. Common causes: missing trailing slash, `127.0.0.1` vs `localhost`, `https` vs `http`, wrong port. They must match exactly.

**"Access blocked: app has not completed verification"** — add your Gmail address under *Test users* on the OAuth consent screen.

**403 with an insufficient-scope message** — you authorised before the `gmail.compose` scope was configured. Disconnect on the Gmail page, then reconnect.

**"Almost no text could be extracted"** — your PDF is a scanned image. Export a text-based PDF, or upload a DOCX.

**429 / rate-limit errors** — set a token budget so the app paces itself instead of provoking the limit:

```ini
LLM_TOKENS_PER_MINUTE=10000       # just below your provider's TPM limit
MAX_CONCURRENT_APPLICATIONS=1
```

Free tiers are small. Groq's free `llama-3.3-70b-versatile` allows 12,000 tokens per minute, while one application uses roughly 25,000 tokens across its five LLM calls — so a single row takes over two minutes, and there is no concurrency to be had. Options, best first:

- **Use a smaller model.** A model like `llama-3.1-8b-instant` typically has a much higher token allowance. Email quality drops somewhat and the critic will reject more often.
- **Switch to a paid provider.** OpenAI's `gpt-4o-mini` is inexpensive and has limits high enough to leave `LLM_TOKENS_PER_MINUTE=0`.
- **Shrink the prompts.** Lower `RESUME_SNIPPET_CHARS` and `JOB_DESCRIPTION_CHARS`; these are the biggest contributors to token usage.
- **Process in smaller batches.** Run 5 rows at a time rather than 40.

Also check your provider's *daily* token cap, not just the per-minute one — a large batch can exhaust a free daily allowance regardless of pacing. Rows that exhaust their retries are marked Failed and can be retried on their own from the results table.

**Emails keep coming back "Needs Review"** — read the critic's issues in the inspector; they're specific. Usually it means the model is drifting toward generic phrasing, which a stronger `LLM_MODEL` fixes. You can also relax `CRITIC_APPROVAL_THRESHOLD`, though I'd read a few emails first before doing that.

**Malformed JSON errors** — some small local models struggle with structured output. Try a larger model or one with native JSON mode.

---

## Security notes

- Secrets live in `.env`, which is gitignored. Nothing is hard-coded.
- The Gmail integration uses official OAuth 2.0. Your password is never requested, seen or stored — only a refresh token, kept in your local database.
- The requested scope is `gmail.compose` only: create drafts and send. It grants no ability to read your inbox.
- **Auto-send is off and gated.** `send_email()` refuses to run unless explicitly passed `allow_send=True`, and the UI only does that behind a checkbox plus a separate confirmation. The default path creates drafts and stops.
- Web research is off by default, so no data leaves your machine except LLM API calls and Gmail API calls.
- `data/` (database and stored resumes) is gitignored. If you deploy this anywhere shared, put it behind authentication — it holds your resume, your token and your application history.

---

## Extending it

The architecture leaves room for the obvious next features:

- **Multiple resume versions** — `Resume` rows already carry a `label`; add a picker and pass the chosen one into the pipeline.
- **Job discovery** (LinkedIn, Wellfound, YC) — write a scraper that emits `JobInput` objects and feed them to `process_batch`; nothing downstream changes.
- **Follow-ups** — `ApplicationRow` already stores dates and status; add a scheduler that queries applications older than N days.
- **Analytics** — response and interview rates fall straight out of the tracker's status field.
- **Email styles** (recruiter vs founder vs referral request) — add prompt variants alongside `email_writer.txt` and select by style.

---

## Licence

Provided as-is for personal use. Review every email before you send it — your name is on it, not the model's.
