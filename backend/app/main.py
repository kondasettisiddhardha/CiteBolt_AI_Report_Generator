"""CiteBolt API.

Auth: email one-time codes, verified into an httpOnly JWT cookie.
Runs: created in SQLite (or Postgres), executed by a background thread, streamed
over SSE, and exportable as Markdown, PDF or Word.
"""

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from fastapi import Body, Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session
import re

from app.models import ContactMessage, OtpCode, Run, Template, User, UserSettings
from app.templates_service import extract_outline_from_upload


from app.text import (
    _normalise_sources_list,
    build_sources_markdown,
    filter_and_renumber_sources,
    normalize_text,
    prepare_report,
    renumber_citations,
    strip_leading_title,
    strip_sources_section,
)

from app.config import (
    ALLOWED_ORIGINS,
    ALLOW_PUBLIC_LONG_REPORTS,
    COOKIE_SAMESITE,
    COOKIE_SECURE,
    DAILY_RUN_LIMIT,
    ENABLE_CITEBOLT_PRESET,
    ENABLE_COLLEGE_TEMPLATE,
    FRONTEND_URL,
    IS_PRODUCTION,
    MAX_ACTIVE_RUNS_PER_USER,
    MAX_CONCURRENT_RUNS,
    MAX_CONTEXT_CHARS,
    MAX_FRONT_MATTER_BYTES,
    MAX_OUTLINE_SECTIONS,
    MAX_PDF_PAGES,
    MAX_PUBLIC_TEMPLATE_SECTIONS,
    MAX_TOPIC_CHARS,
    MAX_UPLOAD_BYTES,
    OTP_IP_MAX_REQUESTS,
    OTP_MAX_ATTEMPTS,
    OTP_MAX_REQUESTS,
    OTP_REQUEST_WINDOW_SECONDS,
    OTP_TTL_SECONDS,
    RUN_RETENTION_DAYS,
    SESSION_COOKIE,
    SESSION_DAYS,
    SUPPORT_EMAIL,
    TRUST_PROXY_HEADERS,
    is_privileged_user,
)
from app.db import get_db, init_db
from app.emailer import send_contact_message, send_otp_code, send_report_ready_email
from app.errors import format_safe_error, sanitize_error_text
from app.export import markdown_to_docx, markdown_to_pdf
from app.models import ContactMessage, OtpCode, Run, User, UserSettings
from app.runtime import cancel_run, get_active, release_reservation, start_run, try_reserve_run
from app.security import (
    create_token,
    generate_otp,
    get_current_user,
    get_optional_user,
    hash_otp,
    new_id,
    verify_otp,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("citebolt")

app = FastAPI(
    title="CiteBolt API",
    version="2.0.0",
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
)

_cors_origins = [
    origin.strip().rstrip("/")
    for origin in ALLOWED_ORIGINS.split(",")
    if origin.strip() and origin.strip() != "*"
]
_clean_frontend = FRONTEND_URL.strip().rstrip("/")
if _clean_frontend.startswith(("http://", "https://")) and _clean_frontend not in _cors_origins:
    _cors_origins.append(_clean_frontend)

REPORT_TYPES = {"auto", "briefing", "deepdive", "architectureblueprint", "researchpaper", "template"}


@app.middleware("http")
async def security_and_csrf_middleware(request: Request, call_next: Any) -> Response:
    # CSRF protection for state-changing API requests (custom header + Origin allowlist).
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if origin is not None:
            clean_origin = origin.strip().rstrip("/")
            if clean_origin not in _cors_origins:
                return JSONResponse(status_code=403, content={"detail": "CSRF origin check failed."})
        has_custom_header = bool(
            request.headers.get("x-requested-with") or request.headers.get("x-citebolt-request")
        )
        has_bearer = request.headers.get("authorization", "").lower().startswith("bearer ")
        if not has_custom_header and not (has_bearer and SESSION_COOKIE not in request.cookies):
            return JSONResponse(status_code=403, content={"detail": "Missing CSRF header."})

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if not IS_PRODUCTION and request.url.path in {"/docs", "/redoc"}:
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; img-src 'self' data: https:; frame-ancestors 'none'",
        )
    else:
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
    return response


# Register CORSMiddleware LAST so it wraps outermost (adds CORS headers even on 401/403/500 & handles OPTIONS preflight).
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def purge_expired_otps(db: Session) -> int:
    """Remove all expired OTP codes from storage."""
    now = datetime.now(timezone.utc)
    res = db.execute(
        delete(OtpCode).where(OtpCode.expires_at < now).execution_options(synchronize_session=False)
    )
    db.commit()
    return int(res.rowcount or 0)


def purge_old_runs(db: Session, retention_days: int) -> int:
    """Delete runs older than retention_days when configured (> 0)."""
    if retention_days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    res = db.execute(
        delete(Run).where(Run.created_at < cutoff).execution_options(synchronize_session=False)
    )
    db.commit()
    return int(res.rowcount or 0)


# Create tables as soon as the module loads as well as on startup, so the app
# works under TestClient and when imported by a worker without a startup hook.
init_db()


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    if RUN_RETENTION_DAYS > 0:
        from app.db import SessionLocal
        with SessionLocal() as db:
            purge_expired_otps(db)
            removed = purge_old_runs(db, RUN_RETENTION_DAYS)
            if removed:
                logger.info("Retention purged %d old runs", removed)
    logger.info("CiteBolt API ready")


# --- health ------------------------------------------------------------
@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


_otp_ip_lock = threading.Lock()
_otp_ip_requests: dict[str, list[float]] = {}


def _check_otp_ip_rate_limit(request: Request | None) -> None:
    if request is None or OTP_IP_MAX_REQUESTS <= 0:
        return
    if TRUST_PROXY_HEADERS:
        xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        client_ip = xff or (request.client.host if request.client else "") or "unknown"
    else:
        client_ip = (request.client.host if request.client else "") or "unknown"
    now_ts = time.time()
    cutoff = now_ts - OTP_REQUEST_WINDOW_SECONDS
    with _otp_ip_lock:
        hits = [ts for ts in _otp_ip_requests.get(client_ip, []) if ts >= cutoff]
        if len(hits) >= OTP_IP_MAX_REQUESTS:
            _otp_ip_requests[client_ip] = hits
            raise HTTPException(
                status_code=429,
                detail="Too many code requests from this network. Try again in a few minutes.",
            )
        hits.append(now_ts)
        _otp_ip_requests[client_ip] = hits


# --- auth --------------------------------------------------------------
@app.post("/api/auth/request-otp")
def request_otp(
    payload: dict[str, Any],
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _check_otp_ip_rate_limit(request)
    email = str(payload.get("email") or "").strip().lower()
    if not email or "@" not in email or len(email) > 320:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")

    purge_expired_otps(db)
    window_start = datetime.now(timezone.utc) - timedelta(seconds=OTP_REQUEST_WINDOW_SECONDS)
    recent = db.scalar(
        select(func.count(OtpCode.id)).where(
            OtpCode.email == email, OtpCode.created_at >= window_start
        )
    )
    if (recent or 0) >= OTP_MAX_REQUESTS:
        raise HTTPException(
            status_code=429,
            detail="Too many codes requested. Try again in a few minutes.",
        )

    code = generate_otp()
    db.add(
        OtpCode(
            email=email,
            code_hash=hash_otp(code),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=OTP_TTL_SECONDS),
        )
    )
    db.commit()

    delivered = send_otp_code(email, code)
    if not delivered and IS_PRODUCTION:
        raise HTTPException(
            status_code=503,
            detail="Email delivery is unavailable right now. Please try again later.",
        )
    return {
        "sent": True,
        "delivered": delivered,
        "detail": "Check your inbox for a 6-digit code."
        if delivered
        else "Email delivery is not configured in this local environment.",
    }


@app.post("/api/auth/verify-otp")
def verify_code(payload: dict[str, Any], response: Response, db: Session = Depends(get_db)) -> dict[str, Any]:
    email = str(payload.get("email") or "").strip().lower()
    code = "".join(ch for ch in str(payload.get("code") or "") if ch.isdigit())
    if not email or len(code) != 6:
        raise HTTPException(status_code=400, detail="Enter the 6-digit code.")

    purge_expired_otps(db)
    record = db.scalars(
        select(OtpCode).where(OtpCode.email == email).order_by(OtpCode.created_at.desc())
    ).first()
    if record is None:
        raise HTTPException(status_code=400, detail="Request a code first.")

    now = datetime.now(timezone.utc)
    expires = record.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < now:
        db.delete(record)
        db.commit()
        raise HTTPException(status_code=400, detail="That code expired. Request a new one.")

    if record.attempts >= OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="Too many attempts. Request a new code.")

    if not verify_otp(code, record.code_hash):
        record.attempts += 1
        db.commit()
        remaining = max(OTP_MAX_ATTEMPTS - record.attempts, 0)
        raise HTTPException(status_code=400, detail=f"Incorrect code. {remaining} attempts left.")

    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(id=new_id(), email=email)
        db.add(user)
        db.commit()

    # Single-use guarantee: erase all pending OTP codes for this email on success.
    db.execute(
        delete(OtpCode).where(OtpCode.email == email).execution_options(synchronize_session=False)
    )
    db.commit()

    token = create_token(user.id)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite=COOKIE_SAMESITE,
        secure=COOKIE_SECURE,
        path="/",
    )
    return {"user": {"id": user.id, "email": user.email}}


@app.post("/api/auth/logout")
def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(SESSION_COOKIE, path="/", samesite=COOKIE_SAMESITE, secure=COOKIE_SECURE)
    response.delete_cookie("citebolt_session", path="/", samesite=COOKIE_SAMESITE, secure=COOKIE_SECURE)
    return {"ok": True}


def _format_utc_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@app.get("/api/auth/me")
def me(user: User | None = Depends(get_optional_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    if user is None:
        raise HTTPException(status_code=401, detail="Not signed in.")
    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today = db.scalar(
        select(func.count(Run.id)).where(Run.user_id == user.id, Run.created_at >= day_start)
    ) or 0
    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "created_at": _format_utc_iso(user.created_at),
            "runs_today": today,
            "daily_limit": DAILY_RUN_LIMIT,
            "runs_left": max(0, DAILY_RUN_LIMIT - today),
            "is_privileged": is_privileged_user(user.email),
        }
    }


# --- runs --------------------------------------------------------------
def _run_payload(run: Run, full: bool = False) -> dict[str, Any]:
    outline_data = json.loads(run.outline_json) if getattr(run, "outline_json", None) else None
    completed_sections = 0
    total_sections = 0
    current_section_title = None
    if outline_data and isinstance(outline_data, list):
        total_sections = len(outline_data)
        completed_sections = min(total_sections, sum(1 for s in outline_data if s.get("completed")))
        for s in outline_data:
            if not s.get("completed"):
                current_section_title = s.get("title") or s.get("heading")
                break

    from app.runtime import get_active
    active = get_active(run.id)
    status = run.status
    if status == "running" and not active:
        status = "interrupted"

    elapsed = run.elapsed_seconds or 0
    if run.status == "running" and run.created_at:
        now = datetime.now(timezone.utc)
        created = run.created_at.replace(tzinfo=timezone.utc) if run.created_at.tzinfo is None else run.created_at
        elapsed = max(elapsed, int((now - created).total_seconds()))

    data: dict[str, Any] = {
        "id": run.id,
        "topic": run.topic,
        "title": run.title or run.topic,
        "report_type": run.report_type,
        "status": status,
        "sources_count": run.sources_count,
        "word_count": run.word_count or (len(run.report_markdown.split()) if run.report_markdown else 0),
        "token_count": run.token_count or 0,
        "cost_usd": float(run.cost_usd or 0.0),
        "elapsed_seconds": elapsed,
        "completed_sections": completed_sections,
        "total_sections": total_sections,
        "current_section_title": current_section_title,
        "length": getattr(run, "length", "standard") or "standard",
        "target_words": getattr(run, "target_words", 4000) or 4000,
        "outline": outline_data,
        "front_matter": json.loads(run.front_matter_json) if getattr(run, "front_matter_json", None) else None,
        "created_at": _format_utc_iso(run.created_at),
        "completed_at": _format_utc_iso(run.completed_at),
        "error_message": sanitize_error_text(run.error_message)
        if (run.status == "failed" and run.error_message)
        else run.error_message,
    }
    if full:
        try:
            sources = json.loads(run.sources_json or "[]")
        except (TypeError, ValueError):
            sources = []
        data["report_markdown"] = run.report_markdown or ""
        data["sources"] = sources
        data["report_type"] = run.report_type
    return data


def _owned_run(run_id: str, user: User, db: Session) -> Run:
    run = db.get(Run, run_id)
    if run is None or not run.user_id or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found.")
    return run


def _validate_outline_payload(outline: Any, *, max_sections: int = MAX_OUTLINE_SECTIONS) -> list[dict[str, Any]]:
    if not isinstance(outline, list) or len(outline) == 0:
        raise HTTPException(status_code=400, detail="Outline must be a non-empty list of sections.")
    if len(outline) > max_sections:
        raise HTTPException(status_code=400, detail=f"Outline cannot exceed {max_sections} sections.")
    cleaned: list[dict[str, Any]] = []
    for item in outline:
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail="Each outline entry must be an object.")
        title = str(item.get("title") or "").strip()
        if not title or len(title) > 200:
            raise HTTPException(status_code=400, detail="Outline section titles must be 1 to 200 characters.")
        try:
            level = int(item.get("level", 1))
        except (TypeError, ValueError):
            level = 1
        if level not in {1, 2, 3}:
            level = 1
        entry = {**item, "title": title, "level": level}
        if "target_words" in item and item["target_words"] is not None:
            try:
                tw = int(item["target_words"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Invalid target_words in outline.")
            entry["target_words"] = max(0, min(5000, tw))
        cleaned.append(entry)
    return cleaned


def _validate_front_matter_payload(fm: Any) -> dict[str, Any]:
    if not isinstance(fm, dict):
        raise HTTPException(status_code=400, detail="front_matter must be an object.")
    if len(json.dumps(fm, ensure_ascii=False)) > MAX_FRONT_MATTER_BYTES:
        raise HTTPException(status_code=400, detail="front_matter exceeds maximum allowed size.")
    members = fm.get("teamMembers")
    if members is not None:
        if not isinstance(members, list) or len(members) > 20:
            raise HTTPException(status_code=400, detail="teamMembers must be a list of at most 20 entries.")
    return fm


@app.get("/api/runs")
def list_runs(
    limit: int = Query(default=20, ge=1, le=100),
    q: str | None = Query(default=None, max_length=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(Run).where(Run.user_id == user.id)
    if q:
        stmt = stmt.where(Run.topic.ilike(f"%{q.strip()}%"))
    stmt = stmt.order_by(Run.created_at.desc()).limit(limit)
    return [_run_payload(run) for run in db.scalars(stmt).all()]


@app.post("/api/research")
def start_research(
    payload: dict[str, Any],
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    topic = str(payload.get("topic") or "").strip().rstrip(".").rstrip(".")
    if not topic:
        raise HTTPException(status_code=400, detail="Enter a topic to research.")
    if len(topic) > MAX_TOPIC_CHARS:
        raise HTTPException(status_code=400, detail=f"Keep the topic under {MAX_TOPIC_CHARS} characters.")

    context = payload.get("context") or ""
    if isinstance(context, dict):
        context = json.dumps(context, ensure_ascii=False)
    context = str(context)
    if len(context) > MAX_CONTEXT_CHARS:
        context = context[:MAX_CONTEXT_CHARS]

    report_type = str(payload.get("reportType") or "auto").strip().lower()
    if report_type not in REPORT_TYPES:
        raise HTTPException(status_code=400, detail="Pick a supported report type.")

    privileged = is_privileged_user(user.email)

    template_outline = payload.get("template_outline") or payload.get("outline")
    front_matter = payload.get("front_matter")
    if template_outline is not None:
        template_outline = _validate_outline_payload(template_outline, max_sections=MAX_OUTLINE_SECTIONS)
    if front_matter is not None:
        front_matter = _validate_front_matter_payload(front_matter)
    is_college_submission = (
        isinstance(template_outline, list) and len(template_outline) > MAX_PUBLIC_TEMPLATE_SECTIONS
    ) or (
        isinstance(front_matter, dict)
        and any(
            front_matter.get(k)
            for k in ("teamMembers", "university", "department", "useCiteboltPreset")
        )
    )
    if not privileged and not ENABLE_COLLEGE_TEMPLATE and is_college_submission:
        raise HTTPException(
            status_code=403,
            detail="The college report template is disabled for public accounts.",
        )

    if isinstance(front_matter, dict) and not ENABLE_CITEBOLT_PRESET:
        front_matter = {**front_matter, "useCiteboltPreset": False}

    length = str(payload.get("length") or "standard").strip().lower()
    if length not in {"short", "standard", "long"}:
        length = "standard"
    if not privileged and not ALLOW_PUBLIC_LONG_REPORTS and length == "long":
        length = "standard"

    raw_target = int(
        payload.get("targetWords")
        or payload.get("target_words")
        or (1800 if length == "short" else 8500 if length == "long" else 4000)
    )
    target_words = min(raw_target, 4000) if (not privileged and not ALLOW_PUBLIC_LONG_REPORTS) else raw_target

    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today = db.scalar(
        select(func.count(Run.id)).where(Run.user_id == user.id, Run.created_at >= day_start)
    )
    if (today or 0) >= DAILY_RUN_LIMIT:
        raise HTTPException(
            status_code=429,
            detail=f"You've reached the limit of {DAILY_RUN_LIMIT} runs today. Try again tomorrow.",
        )

    run_id = new_id()
    ok, limit_status, limit_detail = try_reserve_run(
        run_id,
        user.id,
        max_per_user=MAX_ACTIVE_RUNS_PER_USER,
        max_global=MAX_CONCURRENT_RUNS,
    )
    if not ok:
        raise HTTPException(status_code=limit_status, detail=limit_detail)

    outline_json = (
        json.dumps(template_outline, ensure_ascii=False)
        if template_outline and isinstance(template_outline, list)
        else None
    )
    front_matter_json = (
        json.dumps(front_matter, ensure_ascii=False)
        if front_matter and isinstance(front_matter, dict)
        else None
    )

    if template_outline:
        report_type = "template"

    run = Run(
        id=run_id,
        user_id=user.id,
        topic=topic,
        report_type=report_type,
        status="running",
        context=context,
        length=length,
        target_words=target_words,
        outline_json=outline_json,
        front_matter_json=front_matter_json,
        created_at=datetime.now(timezone.utc),
    )
    try:
        db.add(run)
        db.commit()
    except Exception:
        release_reservation(run_id)
        raise

    initial_state = {
        "run_id": run.id,
        "topic": topic,
        "status": {"current_node": "research", "message": "Starting.", "started_at": None},
        "sources": [],
        "insights": {},
        "report": "",
        "errors": [],
        "event_meta": None,
        "context": context,
        "report_type": report_type,
        "length": length,
        "target_words": target_words,
        "outline": template_outline,
        "front_matter": front_matter,
        "started_at_ts": time.time(),
    }

    start_run(run.id, initial_state, _run_finalise, user_id=user.id)
    return {"run_id": run.id}


_notified_runs_lock = threading.Lock()
_notified_runs: set[str] = set()


def maybe_send_run_complete_email(session: Session, row: Run, prev_status: str | None) -> bool:
    """Send at most one completion email if the user enabled notify_on_complete."""
    try:
        if row.status not in {"completed", "completed_with_warnings"}:
            return False
        if prev_status in {"completed", "completed_with_warnings"}:
            return False
        if not row.user_id:
            return False
        user = session.get(User, row.user_id)
        if not user or not user.email:
            return False
        settings = session.get(UserSettings, row.user_id)
        notify_enabled = bool(settings.notify_on_complete) if settings is not None else False
        if not notify_enabled:
            return False
        with _notified_runs_lock:
            if row.id in _notified_runs:
                return False
            _notified_runs.add(row.id)
        report_title = (row.title or row.topic or "Research report").strip()
        send_report_ready_email(user.email, report_title, row.id)
        return True
    except Exception as exc:
        logger.warning("Completion notification failed for run %s (%s)", getattr(row, "id", "?"), type(exc).__name__)
        return False


def _run_finalise(run_id: str, state: dict[str, Any], cancelled: bool) -> None:
    from app.db import SessionLocal
    from app.llm import compute_cost

    session = SessionLocal()
    try:
        row = session.get(Run, run_id)
        if row is None:
            return
        prev_status = row.status
        now = datetime.now(timezone.utc)
        if cancelled:
            row.status = "failed"
            row.error_message = "Run cancelled."
            row.completed_at = now
        elif state.get("paused"):
            row.status = "Paused: daily token limit reached"
            row.error_message = state.get("pause_reason") or "Paused: daily token limit reached. All progress saved."
            if state.get("report"):
                row.report_markdown = str(state["report"])
                row.word_count = len(str(state["report"]).split())
        elif state.get("report"):
            sources = state.get("sources", [])
            report_title, clean_markdown = prepare_report(
                str(state["report"]), sources, row.topic, report_type=row.report_type
            )
            # Keep every display value computed once per run by the backend.
            cleaned_sources = _normalise_sources_list(sources)
            renumbered_markdown, final_sources = filter_and_renumber_sources(
                clean_markdown, cleaned_sources
            )
            body_for_word_count = strip_sources_section(
                strip_leading_title(renumbered_markdown)
            )
            if state.get("status") == "completed_with_warnings" or state.get("has_warnings"):
                row.status = "completed_with_warnings"
                warning_info = state.get("warning_details") or {}
                row.error_message = json.dumps(warning_info, ensure_ascii=False) if isinstance(warning_info, dict) else str(state.get("warning_message") or "")
            else:
                row.status = "completed"
                row.error_message = None
            row.title = report_title
            row.report_markdown = renumbered_markdown
            row.sources_json = json.dumps(final_sources, ensure_ascii=False)
            row.sources_count = len(final_sources)
            row.word_count = len(body_for_word_count.split())

            total_tokens = int(state.get("token_usage") or 0)
            row.token_count = total_tokens
            cost = float(state.get("cost") or 0.0)
            if cost <= 0.0 and total_tokens > 0:
                cost = compute_cost(state.get("input_tokens", 0), state.get("output_tokens", 0))
            row.cost_usd = cost

            elapsed = int(state.get("elapsed_seconds") or 0)
            if elapsed <= 0 and state.get("started_at_ts"):
                elapsed = max(1, int(time.time() - float(state["started_at_ts"])))
            elif elapsed <= 0 and row.created_at:
                c_at = row.created_at
                if c_at.tzinfo is None:
                    c_at = c_at.replace(tzinfo=timezone.utc)
                elapsed = max(1, int((now - c_at).total_seconds()))
            row.elapsed_seconds = elapsed
            row.error_message = None
            row.completed_at = now
        else:
            errors = state.get("errors") or []
            raw_err = state.get("error_message") or (errors[-1].get("error") if errors else None)
            row.status = "failed"
            row.error_message = sanitize_error_text(str(raw_err)) if raw_err else "No report was produced. [ERR_RUN_FAILED]"
            row.completed_at = now
        session.commit()
        maybe_send_run_complete_email(session, row, prev_status)
    finally:
        session.close()


@app.post("/api/runs/{run_id}/resume")
def resume_run(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    run = _owned_run(run_id, user, db)
    status_lower = (run.status or "").lower()
    if not (status_lower.startswith("pause") or status_lower == "failed"):
        raise HTTPException(status_code=400, detail="Only paused or failed runs can be resumed.")

    ok, limit_status, limit_detail = try_reserve_run(
        run.id,
        user.id,
        max_per_user=MAX_ACTIVE_RUNS_PER_USER,
        max_global=MAX_CONCURRENT_RUNS,
    )
    if not ok:
        raise HTTPException(status_code=limit_status, detail=limit_detail)

    try:
        run.status = "running"
        run.error_message = None
        db.commit()
    except Exception:
        release_reservation(run.id)
        raise

    outline = json.loads(run.outline_json) if run.outline_json else None
    front_matter = json.loads(run.front_matter_json) if run.front_matter_json else None
    if isinstance(front_matter, dict) and not ENABLE_CITEBOLT_PRESET:
        front_matter = {**front_matter, "useCiteboltPreset": False}
    try:
        sources = json.loads(run.sources_json or "[]")
    except Exception:
        sources = []

    resume_state = {
        "run_id": run.id,
        "topic": run.topic,
        "status": {"current_node": "writing", "message": "Resuming from saved sections...", "started_at": None},
        "sources": sources,
        "insights": {},
        "report": run.report_markdown or "",
        "errors": [],
        "event_meta": None,
        "context": run.context or "",
        "report_type": run.report_type,
        "length": run.length or "standard",
        "target_words": run.target_words or 4000,
        "outline": outline,
        "front_matter": front_matter,
        "started_at_ts": time.time(),
    }

    start_run(run.id, resume_state, _run_finalise, user_id=user.id)
    return {"resumed": True, "run_id": run.id}


@app.get("/api/runs/{run_id}")
def get_run(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_payload(_owned_run(run_id, user, db), full=True)


@app.patch("/api/runs/{run_id}")
def rename_run(
    run_id: str,
    payload: dict[str, Any],
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    topic = str(payload.get("topic") or "").strip().rstrip(".")
    if not topic or len(topic) > MAX_TOPIC_CHARS:
        raise HTTPException(status_code=400, detail="Give the run a title under 300 characters.")
    run = _owned_run(run_id, user, db)
    run.topic = topic
    db.commit()
    return _run_payload(run, full=True)


@app.delete("/api/runs/{run_id}")
def delete_run(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    run = _owned_run(run_id, user, db)
    db.delete(run)
    db.commit()
    return {"ok": True}


@app.delete("/api/runs")
def delete_all_runs(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, int]:
    runs = db.scalars(select(Run).where(Run.user_id == user.id)).all()
    for run in runs:
        db.delete(run)
    db.commit()
    return {"deleted": len(runs)}


@app.post("/api/runs/{run_id}/cancel")
def cancel(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    run = _owned_run(run_id, user, db)
    if run.status != "running":
        raise HTTPException(status_code=409, detail="That run already finished.")
    cancel_run(run_id)
    return {"ok": True}


@app.post("/api/runs/{run_id}/finalise")
@app.post("/api/runs/{run_id}/finalize")
def finalise_run_endpoint(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    run = _owned_run(run_id, user, db)
    from app.agents.section_engine import finalise_run_from_sections
    try:
        return finalise_run_from_sections(run.id, session=db)
    except Exception as exc:
        logger.exception("Failed to finalise run %s", run_id)
        raise HTTPException(status_code=400, detail="Failed to finalise run. [ERR_FINALISE]") from exc


@app.post("/api/runs/{run_id}/retry")
def retry_run(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    previous = _owned_run(run_id, user, db)
    if previous.status == "running":
        raise HTTPException(status_code=409, detail="That run is still going.")

    payload = {
        "topic": previous.topic,
        "context": previous.context or "",
        "reportType": previous.report_type or "auto",
    }
    # Reuse the create path so limits and validation apply to retries too.
    return start_research(payload, user=user, db=db)


@app.get("/api/runs/{run_id}/stream")
def stream_run(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    run = _owned_run(run_id, user, db)

    def events() -> Iterator[str]:
        active = get_active(run_id)
        if active is None:
            # Finished before anyone connected: replay the outcome once.
            if run.report_markdown:
                yield _sse(
                    {
                        "type": "report",
                        "report": run.report_markdown,
                        "sources": json.loads(run.sources_json or "[]"),
                    }
                )
            elif run.error_message:
                yield _sse({"type": "error", "message": sanitize_error_text(run.error_message)})
            yield _sse({"type": "end"})
            return

        index = 0
        idle = 0
        while True:
            snapshot = active.snapshot()
            while index < len(snapshot):
                event = snapshot[index]
                if event.get("type") == "report" and event.get("report"):
                    # Keep the live preview free of unsupported glyphs too.
                    event = {**event, "report": normalize_text(event["report"])}
                yield _sse(event)
                index += 1
            if active.done and index >= len(snapshot):
                break
            idle += 1
            if idle > 1200:
                yield _sse({"type": "error", "message": "The run stopped responding."})
                break
            time.sleep(0.25)
        yield _sse({"type": "end"})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/runs/{run_id}/export")
def export_run(
    run_id: str,
    format: str = Query(default="md", pattern="^(md|pdf|docx)$"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    run = _owned_run(run_id, user, db)
    if not run.report_markdown:
        raise HTTPException(status_code=409, detail="That report is not ready yet.")

    try:
        sources = json.loads(run.sources_json or "[]")
    except (TypeError, ValueError):
        sources = []

    report_title = run.title or run.topic
    try:
        if format == "pdf":
            content = markdown_to_pdf(
                run.report_markdown,
                run.topic,
                sources,
                title=report_title,
                report_type=run.report_type or "auto",
            )
            media = "application/pdf"
        elif format == "docx":
            content = markdown_to_docx(
                run.report_markdown,
                report_title,
                sources,
                topic=run.topic,
                report_type=run.report_type or "auto",
            )
            media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        else:
            md_content = run.report_markdown or ""
            if sources and not re.search(r"\n#{1,3}\s*(Sources|References)\b", md_content, re.IGNORECASE):
                md_content = md_content.rstrip() + "\n\n" + build_sources_markdown(sources)
            if not md_content.lstrip().startswith("# "):
                md_content = f"# {report_title}\n\n{md_content}"
            content = md_content.encode("utf-8")
            media = "text/markdown; charset=utf-8"
    except Exception as exc:
        logger.error("Export failed for run %s (format=%s): %s", run_id, format, exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Export failed. Please try again later. [ERR_EXPORT]") from exc

    stem = _slug(report_title or f"report-{run.id[:8]}")
    return Response(
        content=content,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{stem}.{format}"'},
    )


# --- extraction fallback ------------------------------------------------
@app.post("/api/extract")
async def extract_pdf(request: Request, user: User = Depends(get_current_user)) -> dict[str, Any]:
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="No file was uploaded.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Files must stay under 10 MB.")
    
    filename = request.headers.get("X-Filename", "")
    if filename.lower().endswith(".docx") or data.startswith(b"PK\x03\x04"):
        try:
            import io
            import docx

            doc = docx.Document(io.BytesIO(data))
            text = "\n\n".join(p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()).strip()
            if not text:
                raise HTTPException(status_code=422, detail="scan_no_text")
            return {"text": text}
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("DOCX extraction failed: %s", type(exc).__name__)
            raise HTTPException(status_code=422, detail="Couldn't read text from that document.") from exc

    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="That file is not a supported document (.pdf or .docx).")

    try:
        import io

        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > MAX_PDF_PAGES:
            raise HTTPException(
                status_code=400,
                detail=f"PDF exceeds the {MAX_PDF_PAGES}-page limit.",
            )
        pages = [page.extract_text() or "" for page in reader.pages]
        text = "\n\n".join(page.strip() for page in pages if page and page.strip()).strip()
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("PDF extraction failed: %s", type(exc).__name__)
        raise HTTPException(status_code=422, detail="Couldn't read text from that PDF.") from exc

    if not text:
        raise HTTPException(
            status_code=422,
            detail="scan_no_text",
        )
    return {"text": text}


# --- templates ---------------------------------------------------------
@app.post("/api/templates/outline")
async def extract_template_outline(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return await extract_outline_from_upload(file)


@app.get("/api/templates")
def list_templates(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Template).where(Template.user_id == user.id).order_by(Template.created_at.desc())
    ).all()
    return [
        {
            "id": r.id,
            "name": r.name,
            "outline": json.loads(r.outline_json),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@app.post("/api/templates")
def save_template(
    payload: dict[str, Any],
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 100:
        raise HTTPException(status_code=400, detail="Template name is required (max 100 characters).")
    outline = _validate_outline_payload(payload.get("outline"), max_sections=MAX_OUTLINE_SECTIONS)

    tmpl = Template(
        id=new_id(),
        user_id=user.id,
        name=name,
        outline_json=json.dumps(outline, ensure_ascii=False),
        created_at=datetime.now(timezone.utc),
    )
    db.add(tmpl)
    db.commit()
    db.refresh(tmpl)
    return {
        "id": tmpl.id,
        "name": tmpl.name,
        "outline": outline,
        "created_at": tmpl.created_at.isoformat(),
    }


@app.delete("/api/templates/{template_id}")
def delete_template(
    template_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    tmpl = db.get(Template, template_id)
    if not tmpl or tmpl.user_id != user.id:
        raise HTTPException(status_code=404, detail="Template not found.")
    db.delete(tmpl)
    db.commit()
    return {"ok": True}


# --- settings ----------------------------------------------------------
def _settings_payload(settings: UserSettings) -> dict[str, Any]:
    return {
        "default_report_type": settings.default_report_type,
        "default_export_format": settings.default_export_format,
        "theme": settings.theme,
        "notify_on_complete": bool(settings.notify_on_complete),
    }


@app.get("/api/settings")
def get_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    settings = db.get(UserSettings, user.id)
    if settings is None:
        settings = UserSettings(user_id=user.id)
        db.add(settings)
        db.commit()
    return _settings_payload(settings)


@app.put("/api/settings")
def update_settings(
    payload: dict[str, Any],
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    settings = db.get(UserSettings, user.id) or UserSettings(user_id=user.id)
    report_type = str(
        payload.get("default_report_type") or settings.default_report_type or "auto"
    )
    export_format = str(
        payload.get("default_export_format") or settings.default_export_format or "md"
    )
    theme = str(payload.get("theme") or settings.theme or "system")
    if report_type not in REPORT_TYPES:
        raise HTTPException(status_code=400, detail="Unsupported report type.")
    if export_format not in {"md", "pdf", "docx"}:
        raise HTTPException(status_code=400, detail="Unsupported export format.")
    if theme not in {"light", "dark", "system"}:
        raise HTTPException(status_code=400, detail="Unsupported theme.")

    settings.default_report_type = report_type
    settings.default_export_format = export_format
    settings.theme = theme
    if "notify_on_complete" in payload:
        settings.notify_on_complete = bool(payload["notify_on_complete"])
    db.add(settings)
    db.commit()
    return _settings_payload(settings)


# --- privacy: export & full account deletion ---------------------------
@app.get("/api/account/export")
def export_my_data(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Download all personal data stored for the signed-in user as JSON."""
    settings = db.get(UserSettings, user.id)
    runs = db.scalars(
        select(Run).where(Run.user_id == user.id).order_by(Run.created_at.desc())
    ).all()
    templates = db.scalars(
        select(Template).where(Template.user_id == user.id).order_by(Template.created_at.desc())
    ).all()
    contacts = db.scalars(
        select(ContactMessage).where(
            or_(ContactMessage.user_id == user.id, ContactMessage.email == user.email)
        ).order_by(ContactMessage.created_at.desc())
    ).all()

    bundle = {
        "exported_at": _format_utc_iso(datetime.now(timezone.utc)),
        "user": {
            "id": user.id,
            "email": user.email,
            "created_at": _format_utc_iso(user.created_at),
        },
        "settings": _settings_payload(settings) if settings else None,
        "runs": [
            {
                "id": r.id,
                "topic": r.topic,
                "title": r.title,
                "report_type": r.report_type,
                "status": r.status,
                "length": r.length,
                "target_words": r.target_words,
                "context": r.context,
                "outline": json.loads(r.outline_json) if r.outline_json else None,
                "front_matter": json.loads(r.front_matter_json) if r.front_matter_json else None,
                "report_markdown": r.report_markdown,
                "sources": json.loads(r.sources_json) if r.sources_json else [],
                "word_count": r.word_count,
                "token_count": r.token_count,
                "created_at": _format_utc_iso(r.created_at),
                "completed_at": _format_utc_iso(r.completed_at),
            }
            for r in runs
        ],
        "templates": [
            {
                "id": t.id,
                "name": t.name,
                "outline": json.loads(t.outline_json) if t.outline_json else [],
                "created_at": _format_utc_iso(t.created_at),
            }
            for t in templates
        ],
        "contact_messages": [
            {
                "id": m.id,
                "name": m.name,
                "email": m.email,
                "subject": m.subject,
                "message": m.message,
                "created_at": _format_utc_iso(m.created_at),
            }
            for m in contacts
        ],
    }
    raw_bytes = json.dumps(bundle, indent=2, ensure_ascii=False).encode("utf-8")
    return Response(
        content=raw_bytes,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="citebolt-my-data.json"'},
    )


@app.delete("/api/account")
def delete_my_account(
    response: Response,
    payload: dict[str, Any] = Body(default={}),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Permanently delete the user account and all associated data."""
    if str((payload or {}).get("confirm") or "").strip().upper() != "DELETE":
        raise HTTPException(
            status_code=400,
            detail="Confirm account deletion by sending confirm='DELETE'.",
        )

    user_runs = db.scalars(select(Run).where(Run.user_id == user.id)).all()
    for r in user_runs:
        if r.status == "running":
            cancel_run(r.id)
        db.delete(r)

    user_templates = db.scalars(select(Template).where(Template.user_id == user.id)).all()
    for t in user_templates:
        db.delete(t)

    settings = db.get(UserSettings, user.id)
    if settings is not None:
        db.delete(settings)

    otp_res = db.execute(
        delete(OtpCode).where(OtpCode.email == user.email).execution_options(synchronize_session=False)
    )
    msg_res = db.execute(
        delete(ContactMessage)
        .where(or_(ContactMessage.user_id == user.id, ContactMessage.email == user.email))
        .execution_options(synchronize_session=False)
    )
    db.delete(user)
    db.commit()

    response.delete_cookie(SESSION_COOKIE, path="/", samesite=COOKIE_SAMESITE, secure=COOKIE_SECURE)
    response.delete_cookie("citebolt_session", path="/", samesite=COOKIE_SAMESITE, secure=COOKIE_SECURE)
    return {
        "deleted": True,
        "runs_deleted": len(user_runs),
        "templates_deleted": len(user_templates),
        "otp_codes_deleted": int(otp_res.rowcount or 0),
        "contact_messages_deleted": int(msg_res.rowcount or 0),
    }


# --- contact -----------------------------------------------------------
@app.post("/api/contact")
def contact(
    payload: dict[str, Any],
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    name = str(payload.get("name") or "").strip()
    email = str(payload.get("email") or "").strip().lower()
    subject = str(payload.get("subject") or "").strip()
    message = str(payload.get("message") or "").strip()

    if not name or not subject or not message:
        raise HTTPException(status_code=400, detail="Fill in your name, a subject and a message.")
    if "@" not in email:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if len(message) > 5000:
        raise HTTPException(status_code=400, detail="Keep the message under 5,000 characters.")

    db.add(
        ContactMessage(
            name=name[:200],
            email=email[:320],
            subject=subject[:300],
            message=message,
            user_id=user.id if user else None,
        )
    )
    db.commit()
    send_contact_message(name, email, subject, message)
    return {"ok": True}


# --- helpers -----------------------------------------------------------
def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _slug(topic: str) -> str:
    cleaned = "".join(char if char.isalnum() or char in " -" else "" for char in topic)
    return "-".join(cleaned.lower().split())[:60] or "report"


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. [ERR_INTERNAL]", "error_code": "ERR_INTERNAL"},
    )


@app.get("/api/config")
def public_config() -> dict[str, Any]:
    return {
        "support_email": SUPPORT_EMAIL,
        "enable_citebolt_preset": ENABLE_CITEBOLT_PRESET,
        "enable_college_template": ENABLE_COLLEGE_TEMPLATE,
        "allow_public_long_reports": ALLOW_PUBLIC_LONG_REPORTS,
        "daily_run_limit": DAILY_RUN_LIMIT,
        "max_public_template_sections": MAX_PUBLIC_TEMPLATE_SECTIONS,
        "run_retention_days": RUN_RETENTION_DAYS,
    }
