"""Application configuration.

Every setting comes from the environment (loaded from backend/.env when it
exists). `env.example` shows the expected shape.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_CANDIDATES = [BASE_DIR.parent / ".env", BASE_DIR / ".env"]
ENV_FILE = next((path for path in ENV_CANDIDATES if path.is_file()), ENV_CANDIDATES[0])

try:
    from dotenv import load_dotenv

    load_dotenv(ENV_FILE, override=False)
except ImportError:  # pragma: no cover - dotenv is in requirements.txt
    pass


def _read_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _read_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return default


# --- Environment & Feature Flags ---------------------------------------
ENV = os.getenv("ENV", "development").strip().lower()
IS_PRODUCTION = ENV in {"prod", "production"}
ENABLE_CITEBOLT_PRESET = _read_bool("ENABLE_CITEBOLT_PRESET", not IS_PRODUCTION)
ENABLE_COLLEGE_TEMPLATE = _read_bool("ENABLE_COLLEGE_TEMPLATE", not IS_PRODUCTION)
ALLOW_PUBLIC_LONG_REPORTS = _read_bool("ALLOW_PUBLIC_LONG_REPORTS", not IS_PRODUCTION)
PRIVILEGED_EMAILS = {
    e.strip().lower() for e in os.getenv("PRIVILEGED_EMAILS", "").split(",") if e.strip()
}


def is_privileged_user(email: str | None) -> bool:
    """Return True if the signed-in email belongs to a privileged/admin allowlist."""
    return bool(email and email.strip().lower() in PRIVILEGED_EMAILS)


# --- Research pipeline -------------------------------------------------
TARGET_SOURCE_COUNT = 5
DEFAULT_RETRIES = 2
DEFAULT_BACKOFF = 2

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
_fallback_raw = os.getenv("GROQ_FALLBACK_MODELS", "")
GROQ_FALLBACK_MODELS: list[str] = [
    m.strip() for m in _fallback_raw.split(",") if m.strip()
]
if not GROQ_FALLBACK_MODELS:
    GROQ_FALLBACK_MODELS = ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "")

# --- Model Pricing (USD per 1M tokens) ---------------------------------
MODEL_PRICING: dict[str, dict[str, float]] = {
    "openai/gpt-oss-120b": {"input_per_million": 0.15, "output_per_million": 0.60},
    "qwen/qwen3.8-27b": {"input_per_million": 0.20, "output_per_million": 0.60},
    "openai/gpt-oss-20b": {"input_per_million": 0.08, "output_per_million": 0.24},
    "llama-3.3-70b-versatile": {"input_per_million": 0.59, "output_per_million": 0.79},
    "llama-3.1-70b-versatile": {"input_per_million": 0.59, "output_per_million": 0.79},
    "llama-3.1-8b-instant": {"input_per_million": 0.05, "output_per_million": 0.08},
    "mixtral-8x7b-32768": {"input_per_million": 0.24, "output_per_million": 0.24},
    "default": {"input_per_million": 0.20, "output_per_million": 0.50},
}

# --- Server ------------------------------------------------------------
HOST = os.getenv("HOST", "127.0.0.1")
PORT = _read_int("PORT", 8000)
TRUST_PROXY_HEADERS = _read_bool("TRUST_PROXY_HEADERS", False)
ALLOWED_ORIGINS = os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173,http://127.0.0.1:4173",
)
RUN_TTL_SECONDS = _read_int("RUN_TTL_SECONDS", 3600)
RETRIES = _read_int("RETRIES", DEFAULT_RETRIES)
BACKOFF = _read_int("BACKOFF", DEFAULT_BACKOFF)

# --- Database ----------------------------------------------------------
# SQLite by default; set DATABASE_URL to a Postgres URL to switch drivers.
DATABASE_URL = os.getenv("DATABASE_URL", "")

# --- Auth --------------------------------------------------------------
_DEV_INSECURE_JWT_SECRET = "dev-insecure-secret-change-me"


def validate_jwt_secret(raw_secret: str | None) -> str:
    """Validate that JWT_SECRET is set and not the insecure dev default."""
    secret = (raw_secret or "").strip()
    if not secret or secret == _DEV_INSECURE_JWT_SECRET:
        raise RuntimeError(
            "Refusing to start: JWT_SECRET must be set to a non-empty secret and cannot be "
            f"'{_DEV_INSECURE_JWT_SECRET}'. Set JWT_SECRET in backend/.env or environment variables."
        )
    return secret


JWT_SECRET = validate_jwt_secret(os.getenv("JWT_SECRET", ""))
SESSION_COOKIE = "citebolt_session"
SESSION_DAYS = _read_int("SESSION_DAYS", 7)
OTP_TTL_SECONDS = _read_int("OTP_TTL_SECONDS", 600)
OTP_MAX_ATTEMPTS = _read_int("OTP_MAX_ATTEMPTS", 5)
OTP_MAX_REQUESTS = _read_int("OTP_MAX_REQUESTS", 3)
OTP_IP_MAX_REQUESTS = _read_int("OTP_IP_MAX_REQUESTS", 10)
OTP_REQUEST_WINDOW_SECONDS = _read_int("OTP_REQUEST_WINDOW_SECONDS", 600)
OTP_RESEND_SECONDS = _read_int("OTP_RESEND_SECONDS", 30)

# --- Email -------------------------------------------------------------
EMAIL_PROVIDER = os.getenv("EMAIL_PROVIDER", "").strip().lower()
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
BREVO_API_KEY = os.getenv("BREVO_API_KEY", "")
FROM_EMAIL = os.getenv("FROM_EMAIL", "CiteBolt <onboarding@resend.dev>")
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = _read_int("SMTP_PORT", 587)
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "")
SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", CONTACT_EMAIL or "")
APP_NAME = os.getenv("APP_NAME", "CiteBolt")

# --- Limits ------------------------------------------------------------
DAILY_RUN_LIMIT = _read_int("DAILY_RUN_LIMIT", 3)
MAX_ACTIVE_RUNS_PER_USER = _read_int("MAX_ACTIVE_RUNS_PER_USER", 1)
MAX_CONCURRENT_RUNS = _read_int("MAX_CONCURRENT_RUNS", 1)
MAX_PUBLIC_TEMPLATE_SECTIONS = _read_int("MAX_PUBLIC_TEMPLATE_SECTIONS", 25)
MAX_OUTLINE_SECTIONS = _read_int("MAX_OUTLINE_SECTIONS", 150)
MAX_FRONT_MATTER_BYTES = _read_int("MAX_FRONT_MATTER_BYTES", 32_000)
MAX_PDF_PAGES = _read_int("MAX_PDF_PAGES", 100)
MAX_TOPIC_CHARS = _read_int("MAX_TOPIC_CHARS", 300)
MAX_CONTEXT_CHARS = _read_int("MAX_CONTEXT_CHARS", 40000)
MAX_UPLOAD_BYTES = _read_int("MAX_UPLOAD_BYTES", 10 * 1024 * 1024)
RUN_RETENTION_DAYS = _read_int("RUN_RETENTION_DAYS", 0)

# --- Frontend & Cookies ------------------------------------------------
FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")


def resolve_cookie_settings(
    samesite_raw: str | None,
    secure_raw: str | None,
    frontend_url: str,
) -> tuple[str, bool]:
    """Resolve session cookie (samesite, secure) attributes from env vars."""
    samesite = (samesite_raw or "lax").strip().lower()
    if samesite not in {"lax", "strict", "none"}:
        raise RuntimeError(
            f"Unsupported COOKIE_SAMESITE value '{samesite_raw}'. Use 'lax', 'strict', or 'none'."
        )
    sec_str = (secure_raw or "").strip().lower()
    if sec_str in {"1", "true", "yes"}:
        secure = True
    elif sec_str in {"0", "false", "no"}:
        secure = False
    else:
        secure = frontend_url.lower().startswith("https://") or samesite == "none"
    return samesite, secure


COOKIE_SAMESITE, COOKIE_SECURE = resolve_cookie_settings(
    os.getenv("COOKIE_SAMESITE"),
    os.getenv("COOKIE_SECURE"),
    FRONTEND_URL,
)
