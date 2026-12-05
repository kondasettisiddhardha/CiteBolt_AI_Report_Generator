# CiteBolt

AI research assistant that turns a topic (and optional uploaded documents) into a structured, source-cited report with PDF, Word, and Markdown exports.

**Live demo:** https://cite-bolt-ai-report-generator.vercel.app  
*Note: hosted on a free Render instance that sleeps when idle, so the first request after inactivity can take ~60 seconds to wake up.*
**Trying it:** sign in with your email. A 6-digit code is sent by CiteBolt (check your Spam folder if it doesn't arrive). Each account can generate 3 reports per day.
---
## Why I Built It

I wanted to see how far a small team of AI agents could go at turning a plain question into a report with real, checkable sources. Getting a model to write was the easy part. The hard part was making it trustworthy: filtering out irrelevant sources, rejecting invented statistics, and validating every citation. I then took the project from my laptop to production, with a Docker backend, a Postgres database, email-OTP login and a same-origin proxy so login works in browsers that block third-party cookies.
## Screenshots

| Page | Preview |
| --- | --- |
| Landing | ![CiteBolt landing page showing topic composer overview and features](docs/screenshots/landing.png) |
| New Run | ![New run form with topic, length preset, report type, and file upload](docs/screenshots/new-run.png) |
| Run Progress | ![Live pipeline progress tracking Research, Analysis, and Writing stages](docs/screenshots/progress.png) |
| Report View | ![Generated report reader with clickable inline citations and sources list](docs/screenshots/report.png) |
| PDF Export | ![Exported A4 PDF report with summary callout, headings, and cited sources](docs/screenshots/export-pdf.png) |
| Settings | ![User settings page for theme, default format, data export, and account deletion](docs/screenshots/settings.png) |

---

## What It Does

- **Multi-agent report generation:** Takes a topic (plus optional `.pdf`, `.docx`, `.txt`, or `.md` uploads), runs web research with citations, synthesizes structured insights, and drafts a formatted Markdown report.
- **Citation & grounding controls:** Validates inline citation markers against collected sources, filters off-topic web hits, removes bracketed meta-notes/placeholders, and checks numeric measurements against stored source text.
- **Exports:** Download finished reports as **PDF** (`ReportLab` A4 layout), **Word (`.docx`)** (`python-docx`), or clean **Markdown (`.md`)**.
- **Passwordless email OTP auth:** 6-digit one-time login codes verified into an `httpOnly` session cookie.
- **Run management & templates:** Per-user run history, pause/resume, cancel, retry, title editing, customizable outlines, and saved reusable outline templates.
- **College project report mode (local install):** an optional 110-section template for academic project reports. It is disabled on the public demo to protect the shared AI quota; a sample is on the Examples page.
---

## Architecture

```mermaid
flowchart LR
  B[Browser] --> V[Vercel<br/>Static Frontend + /api Rewrite]
  V --> R[Render Docker<br/>FastAPI Backend]
  subgraph Pipeline[LangGraph Agents]
    RS[Research<br/>Tavily / DuckDuckGo] --> AN[Analysis<br/>Groq LLM] --> WR[Writer<br/>Groq LLM]
  end
  R --> Pipeline
  R --> DB[(Neon Postgres)]
  R --> BR[[Brevo Email API]]
```

**Same-origin proxy & streaming:** Vercel rewrites `/api/(.*)` directly to the Render backend (`vercel.json`) while the frontend uses relative `/api` paths (`VITE_API_BASE` unset). This makes session cookies first-party (`SameSite=Lax`, `Secure`, `HttpOnly`, no `Domain` attribute), avoiding third-party cookie blocking in Incognito, Safari, and Firefox. Run progress connects over **SSE** (`/api/runs/{id}/stream`) and automatically retries with exponential backoff (up to 3 attempts) before degrading cleanly to periodic polling (`GET /api/runs/{id}`) if an edge proxy buffers or closes the stream.

---

## Tech Stack

| Layer | Technologies |
| --- | --- |
| Frontend | React 19, TypeScript, Vite 6, Tailwind CSS v4, React Router v7, `pdfjs-dist` (`pdf.js`), `react-markdown` |
| Backend | Python 3.12, FastAPI, Uvicorn, SQLAlchemy, Pydantic, `httpx`, `pypdf`, ReportLab, `python-docx` |
| AI & Search | LangGraph, `langchain-core`, `langchain-groq`, Groq (`openai/gpt-oss-120b` + fallbacks), Tavily Search (`ddgs` fallback) |
| Data & Email | SQLite (local default), Neon PostgreSQL (`psycopg`) in production; Brevo API (also supports Resend, SMTP, console) |
| Hosting | Vercel (static SPA + `/api/*` rewrite), Render (Docker backend) |

---

## Security & Privacy Highlights

- **Sessions:** HS256 JWT stored in an `httpOnly` cookie (`SameSite=Lax`, `Secure` in HTTPS, host-only with no `Domain`). Startup refuses to boot if `JWT_SECRET` is missing or left as the insecure dev placeholder.
- **CSRF protection:** State-changing `/api/*` requests require both a custom `X-Requested-With` header and an `Origin` matching `ALLOWED_ORIGINS` / `FRONTEND_URL`.
- **OTP hardening & rate limits:** 6-digit codes are stored as salted PBKDF2-HMAC-SHA256 hashes (120,000 iterations), compared in constant time, single-use, valid for 10 minutes, locked after 5 failed attempts, and rate-limited per email (3 per 10 min) and per client IP (10 per 10 min using the first `X-Forwarded-For` hop when `TRUST_PROXY_HEADERS=true`). Expired codes are purged automatically.
- **Per-user authorization:** Every run, stream, export, template, and settings endpoint verifies ownership against the signed-in user ID.
- **Headers & CSP:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, and strict CSP (`connect-src 'self'` in production, `frame-ancestors 'none'`).
- **Input sanitisation & error safety:** Enforces size/page bounds on topics (300 chars), context (40,000 chars), uploads (10 MB), PDFs (100 pages), and outlines; sanitises HTML/URLs on export and strips raw provider errors/keys from API responses.
- **User data control & retention:** Full personal data JSON export (`GET /api/account/export`), cascading account deletion (`DELETE /api/account`), and optional automatic cleanup of old runs on startup (`RUN_RETENTION_DAYS`).

---

## Local Setup

Copy [backend/env.example](backend/env.example) to `backend/.env` and set `JWT_SECRET` (e.g. `python -c "import secrets;print(secrets.token_urlsafe(48))"`) and `GROQ_API_KEY`. Leaving `EMAIL_PROVIDER` / keys unset prints login OTP codes to the backend console. Optionally copy [.env.example](.env.example) to `.env.local` (leave `VITE_API_BASE` empty to use the Vite dev proxy on port `8001`).

### Windows (PowerShell)

```powershell
# 1. Backend (runs on 127.0.0.1:8001 to match Vite's /api proxy)
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item env.example .env
uvicorn app.main:app --reload --host 127.0.0.1 --port 8001

# 2. Frontend (in a new terminal from repo root, opens http://localhost:5173)
npm install
npm run dev
```

### macOS / Linux

```bash
# 1. Backend (runs on 127.0.0.1:8001 to match Vite's /api proxy)
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp env.example .env
uvicorn app.main:app --reload --host 127.0.0.1 --port 8001

# 2. Frontend (in a new terminal from repo root, opens http://localhost:5173)
npm install
npm run dev
```

See [DEPLOY.md](DEPLOY.md) for all environment variables and production configuration.

---

## Tests

The backend test suite mocks LLM and web-search calls and does not hit live external APIs:

```bash
python -m unittest discover -s backend/tests   # 136 unit tests
npm run build                                 # TypeScript check + production Vite build
```

---

## Deployment

CiteBolt deploys as three components: **Neon Postgres** (managed database via `DATABASE_URL`), **Render** (Docker service built from [backend/Dockerfile](backend/Dockerfile) with `COOKIE_SAMESITE=lax`, `COOKIE_SECURE=true`, `TRUST_PROXY_HEADERS=true`, and Vercel origins configured), and **Vercel** (static frontend with `VITE_API_BASE` unset so `/api/*` proxies to Render). See [DEPLOY.md](DEPLOY.md) for the full variable reference.

---

## Limitations

- **Free-tier cold starts & shared quota:** Idle backend containers sleep and take ~60s to respond on first wake; Groq free-tier TPM/TPD limits are shared, so per-user daily runs (`DAILY_RUN_LIMIT`, default `3`) and concurrent runs (`MAX_CONCURRENT_RUNS`, default `1`) are capped.
- **AI-generated accuracy:** Reports are generated by LLMs and may still include claims, phrasing, or interpretations not fully backed by the cited sources — always verify critical facts against the linked references.
- **Security posture:** Standard web protections are implemented in code, but the application has not undergone an independent third-party security audit.

## Author

**[Kondasetti Siddhardha]**: final-year B.Tech CSE (AI & ML)
