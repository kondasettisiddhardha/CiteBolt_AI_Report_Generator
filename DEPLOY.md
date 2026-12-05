# Deploying CiteBolt

This guide covers deploying CiteBolt with a **Render Docker backend**, an **external PostgreSQL database**, and a **Vercel static frontend** that proxies `/api/*` through a same-origin rewrite in `vercel.json`.

## Architecture Overview

- **Backend**: FastAPI + Uvicorn container built from [backend/Dockerfile](backend/Dockerfile). Set the service **Root Directory** to `backend` on Render (it installs `requirements.txt` and starts `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}`).
- **Database**: External PostgreSQL via `DATABASE_URL` (`postgres://...` and `postgresql://...` are automatically adapted to `postgresql+psycopg://...`). Tables are created automatically at startup via SQLAlchemy `Base.metadata.create_all()`. Local development defaults to SQLite when `DATABASE_URL` is unset.
- **Frontend & Same-Origin API Proxy**: Static Vite build (`npm run build` -> `dist/`). Remove/omit `VITE_API_BASE` in Vercel so the frontend issues relative `/api/...` requests. `vercel.json` rewrites `/api/(.*)` directly to `https://citebolt-ai-report-generator.onrender.com/api/$1` (before the SPA `/(.*) -> /index.html` fallback). Local dev also leaves `VITE_API_BASE` empty so `/api` uses the Vite proxy in `vite.config.ts`.
- **First-Party Auth Cookies**: Because Vercel proxies `/api/*` on the same origin, third-party cookie blocking in Incognito, Safari, and Firefox no longer applies. On Render, set `COOKIE_SAMESITE=lax`, `COOKIE_SECURE=true`, `FRONTEND_URL=https://cite-bolt-ai-report-generator.vercel.app`, `ALLOWED_ORIGINS=https://cite-bolt-ai-report-generator.vercel.app`, and `TRUST_PROXY_HEADERS=true`. (Cookies are set host-only with no `Domain` attribute, CSRF verifies the forwarded `Origin` against `ALLOWED_ORIGINS`/`FRONTEND_URL`, and `TRUST_PROXY_HEADERS=true` extracts the client IP from the first `X-Forwarded-For` hop behind Vercel + Render.)
- **Long Runs / Progress Updates**: Run progress connects over SSE (`/api/runs/{id}/stream`) and automatically reconnects with exponential backoff before degrading cleanly to periodic polling (`GET /api/runs/{id}`) if Vercel buffers or closes a long-lived stream.

---

## Environment Variables

### Backend Variables (`backend/app/config.py`)

| Variable | One-line purpose |
| --- | --- |
| `GROQ_API_KEY` | Required API key for Groq LLM inference during report generation. |
| `GROQ_MODEL` | Primary Groq model identifier (default: `openai/gpt-oss-120b`). |
| `GROQ_FALLBACK_MODELS` | Comma-separated fallback Groq models used when daily token limits are hit. |
| `TAVILY_API_KEY` | Optional Tavily Search API key for source retrieval (falls back to DuckDuckGo if unset). |
| `HOST` | Bind host for direct backend launches (default: `127.0.0.1`; Docker CMD binds `0.0.0.0`). |
| `PORT` | HTTP listen port injected by the host platform (default: `8000`). |
| `TRUST_PROXY_HEADERS` | Set `true` behind Render's reverse proxy to rate-limit OTP requests using the first `X-Forwarded-For` client IP hop (default: `false` locally). |
| `ALLOWED_ORIGINS` | Comma-separated frontend origins allowed by CORS with credentials. |
| `FRONTEND_URL` | Public URL of the deployed frontend (used in email links, CORS, and cookie defaults). |
| `COOKIE_SAMESITE` | Session cookie `SameSite` attribute: `lax`, `strict`, or `none` (set `lax` when using Vercel `/api` rewrite). |
| `COOKIE_SECURE` | Session cookie `Secure` flag (`true`/`false`; set `true` in production HTTPS). |
| `DATABASE_URL` | PostgreSQL connection URL (`postgres://` or `postgresql://`); leave empty for local SQLite. |
| `JWT_SECRET` | Required HMAC signing key for session JWT cookies (refuses startup if empty or dev default). |
| `SESSION_DAYS` | Number of days before an issued session JWT cookie expires (default: `7`). |
| `OTP_TTL_SECONDS` | Validity window in seconds for emailed login OTP codes (default: `600`). |
| `OTP_MAX_ATTEMPTS` | Maximum incorrect verification attempts permitted per OTP code (default: `5`). |
| `OTP_MAX_REQUESTS` | Maximum OTP requests allowed per email within the rate window (default: `3`). |
| `OTP_IP_MAX_REQUESTS` | Maximum OTP requests allowed per client IP within the rate window (default: `10`). |
| `OTP_REQUEST_WINDOW_SECONDS` | Rolling rate-limit window in seconds for OTP requests (default: `600`). |
| `OTP_RESEND_SECONDS` | Cooldown interval in seconds before requesting another OTP code (default: `30`). |
| `EMAIL_PROVIDER` | Explicit outbound email transport: `brevo`, `resend`, `smtp`, `console`, or empty for auto. |
| `BREVO_API_KEY` | Brevo transactional API key used when `EMAIL_PROVIDER=brevo` (or auto-detected). |
| `RESEND_API_KEY` | Resend API key used when `EMAIL_PROVIDER=resend` (or auto-detected). |
| `FROM_EMAIL` | Sender address (and optional display name) shown on OTP and report-ready emails. |
| `SMTP_HOST` | SMTP server hostname used when sending via SMTP (or fallback when configured). |
| `SMTP_PORT` | SMTP server port for STARTTLS connections (default: `587`). |
| `SMTP_USER` | SMTP authentication username for outbound mail. |
| `SMTP_PASS` | SMTP authentication password or app password for outbound mail. |
| `CONTACT_EMAIL` | Recipient inbox address where contact-form submissions are forwarded. |
| `SUPPORT_EMAIL` | Public support email exposed by `/api/config` (defaults to `CONTACT_EMAIL`). |
| `APP_NAME` | Application name prefix used in contact email subjects (default: `CiteBolt`). |
| `ENV` | Deployment mode (`development` or `production`); in `production` disables `/docs`, `/redoc`, `/openapi.json` and dev OTP console fallback. |
| `ENABLE_CITEBOLT_PRESET` | Exposes and enables the CiteBolt preset facts option (defaults `false` in production, `true` locally). |
| `ENABLE_COLLEGE_TEMPLATE` | Allows public users to run the 110-section college template (defaults `false` in production, `true` locally). |
| `ALLOW_PUBLIC_LONG_REPORTS` | Allows public users to select `long` reports (defaults `false` in production, `true` locally). |
| `PRIVILEGED_EMAILS` | Comma-separated email addresses exempt from public length and college template restrictions. |
| `DAILY_RUN_LIMIT` | Maximum report generation runs allowed per user per UTC day (default: `3`). |
| `MAX_ACTIVE_RUNS_PER_USER` | Maximum simultaneous active runs permitted per user (default: `1`). |
| `MAX_CONCURRENT_RUNS` | Global cap on simultaneous active runs per backend instance (default: `1`; free Groq API keys share ~8000 TPM org-wide, so running more than one report at once triggers rate limits). |
| `MAX_PUBLIC_TEMPLATE_SECTIONS` | Maximum custom outline sections permitted for non-privileged users when college template is off (default: `25`). |
| `MAX_OUTLINE_SECTIONS` | Maximum outline sections allowed per submitted template/run request (default: `150`). |
| `MAX_FRONT_MATTER_BYTES` | Maximum serialized byte size allowed for `front_matter` payloads (default: `32000`). |
| `MAX_PDF_PAGES` | Maximum PDF pages allowed in `/api/extract` and outline uploads (default: `100`). |
| `RUN_RETENTION_DAYS` | Optional automatic cleanup deleting runs older than N days on startup (`0` disables, default: `0`). |
| `MAX_TOPIC_CHARS` | Maximum allowed character length for a report topic (default: `300`). |
| `MAX_CONTEXT_CHARS` | Maximum allowed character length for user-supplied context text (default: `40000`). |
| `MAX_UPLOAD_BYTES` | Maximum upload file size in bytes for source extraction and outlines (default: `10485760`). |
| `RETRIES` | Default pipeline retry count on transient node failures (default: `2`). |
| `BACKOFF` | Base backoff duration in seconds between pipeline retries (default: `2`). |
| `RUN_TTL_SECONDS` | In-memory active run event buffer retention duration in seconds (default: `3600`). |

### Frontend Variables (`src/`)

| Variable | One-line purpose |
| --- | --- |
| `VITE_API_BASE` | Leave unset/empty on Vercel (same-origin `/api` rewrite) and locally (Vite proxy). |
| `VITE_API_URL` | Legacy alias supported as fallback if `VITE_API_BASE` is unset (leave unset in production). |
| `VITE_SUPPORT_EMAIL` | Optional support email address rendered on the Contact page. |
