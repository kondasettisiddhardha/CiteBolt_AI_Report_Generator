"""Outbound email: explicit EMAIL_PROVIDER (brevo, resend, smtp, console) or auto-detect."""

import html as html_lib
import logging
import smtplib
from email.message import EmailMessage
from email.utils import parseaddr

import httpx

from app.config import (
    APP_NAME,
    BREVO_API_KEY,
    CONTACT_EMAIL,
    EMAIL_PROVIDER,
    FROM_EMAIL,
    FRONTEND_URL,
    IS_PRODUCTION,
    RESEND_API_KEY,
    SMTP_HOST,
    SMTP_PASS,
    SMTP_PORT,
    SMTP_USER,
)

logger = logging.getLogger(__name__)


def mask_email(email: str) -> str:
    """Mask an email address for logs (e.g. alice@gmail.com -> a***@gmail.com)."""
    raw = (email or "").strip()
    if "@" not in raw:
        return "***"
    local, domain = raw.split("@", 1)
    prefix = local[:1] if local else ""
    return f"{prefix}***@{domain}"


def provider_name() -> str:
    explicit = (EMAIL_PROVIDER or "").strip().lower()
    if explicit in {"brevo", "resend", "smtp", "console"}:
        return explicit
    if RESEND_API_KEY:
        return "resend"
    if BREVO_API_KEY:
        return "brevo"
    if SMTP_HOST:
        return "smtp"
    return "console"


def _parse_sender(from_email: str) -> dict[str, str]:
    name, addr = parseaddr(from_email or "")
    sender: dict[str, str] = {"email": addr or from_email.strip()}
    if name:
        sender["name"] = name
    return sender


def _send_via_resend(to: str, subject: str, html: str, text: str) -> bool:
    if not RESEND_API_KEY:
        logger.warning("EMAIL_PROVIDER=resend selected, but RESEND_API_KEY is not set")
        return False
    try:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {RESEND_API_KEY}"},
            json={
                "from": FROM_EMAIL,
                "to": [to],
                "subject": subject,
                "html": html,
                "text": text or subject,
            },
            timeout=15.0,
        )
        response.raise_for_status()
        return True
    except httpx.HTTPStatusError as exc:  # pragma: no cover - network
        logger.warning("Resend HTTP error (status=%s)", exc.response.status_code)
    except Exception as exc:  # pragma: no cover - network
        logger.warning("Resend failed (%s)", type(exc).__name__)
    return False


def _send_via_brevo(to: str, subject: str, html: str, text: str) -> bool:
    if not BREVO_API_KEY:
        logger.warning("EMAIL_PROVIDER=brevo selected, but BREVO_API_KEY is not set")
        return False
    try:
        response = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": BREVO_API_KEY, "accept": "application/json"},
            json={
                "sender": _parse_sender(FROM_EMAIL),
                "to": [{"email": to}],
                "subject": subject,
                "htmlContent": html,
                "textContent": text or subject,
            },
            timeout=15.0,
        )
        response.raise_for_status()
        return True
    except httpx.HTTPStatusError as exc:  # pragma: no cover - network
        logger.warning("Brevo HTTP error (status=%s)", exc.response.status_code)
    except Exception as exc:  # pragma: no cover - network
        logger.warning("Brevo failed (%s)", type(exc).__name__)
    return False


def _send_via_smtp(to: str, subject: str, html: str, text: str) -> bool:
    if not SMTP_HOST:
        logger.warning("EMAIL_PROVIDER=smtp selected, but SMTP_HOST is not set")
        return False
    try:
        message = EmailMessage()
        message["From"] = FROM_EMAIL
        message["To"] = to
        message["Subject"] = subject
        message.set_content(text or subject)
        message.add_alternative(html, subtype="html")
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.starttls()
            if SMTP_USER:
                server.login(SMTP_USER, SMTP_PASS)
            server.send_message(message)
        return True
    except Exception as exc:  # pragma: no cover - network
        logger.warning("SMTP failed (%s)", type(exc).__name__)
    return False


def send_email(to: str, subject: str, html: str, text: str = "", *, kind: str = "email") -> bool:
    """Send one email using EMAIL_PROVIDER (or auto-detect). Returns True when delivered."""
    from app import config as app_config

    chosen = provider_name()
    if chosen == "brevo":
        if _send_via_brevo(to, subject, html, text):
            return True
    elif chosen == "resend":
        if _send_via_resend(to, subject, html, text):
            return True
    elif chosen == "smtp":
        if _send_via_smtp(to, subject, html, text):
            return True

    masked = mask_email(to)
    if app_config.IS_PRODUCTION:
        logger.warning("Email delivery unavailable in production (to=%s kind=%s provider=%s)", masked, kind, chosen)
        return False

    # Never log OTP codes, subjects, or email bodies even in local dev mode.
    logger.info("Email delivery skipped (dev mode) to=%s kind=%s provider=%s", masked, kind, chosen)
    return False


def _otp_html(code: str) -> str:
    return f"""\
<div style="background:#0a0a0a;padding:32px;font-family:Inter,Helvetica,Arial,sans-serif">
  <div style="max-width:480px;margin:0 auto;background:#0f0f10;border:1px solid rgba(255,255,255,.1);border-radius:16px;padding:32px;color:#e5e5e5">
    <p style="margin:0 0 8px;font-size:14px;letter-spacing:0.12em;text-transform:uppercase;"><span style="color:#14b8a6;font-weight:700;">CITE</span><span style="color:#ffffff;font-weight:700;">BOLT</span></p>
    <h1 style="margin:0 0 16px;font-size:22px;color:#ffffff">Your sign-in code</h1>
    <p style="margin:0 0 20px;font-size:14px;line-height:1.6;color:#b3b3b3">
      Enter this code to finish signing in. It expires in 10 minutes.
    </p>
    <p style="margin:0 0 20px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:32px;letter-spacing:.32em;color:#ffffff">{code}</p>
    <p style="margin:0;font-size:12px;color:#8a8a8a">
      If you didn't request this code you can ignore this email.
    </p>
  </div>
</div>"""


def send_otp_code(email: str, code: str) -> bool:
    return send_email(
        email,
        f"Your CiteBolt sign-in code: {code}",
        _otp_html(code),
        text=f"Your CiteBolt sign-in code is {code}. It expires in 10 minutes.",
        kind="otp",
    )


def send_contact_message(name: str, email: str, subject: str, message: str) -> bool:
    from app import config as app_config

    if not CONTACT_EMAIL:
        if app_config.IS_PRODUCTION:
            logger.warning("Contact form ignored in production (CONTACT_EMAIL not set, from=%s)", mask_email(email))
        else:
            logger.info("Contact form skipped (no CONTACT_EMAIL set) from=%s", mask_email(email))
        return False
    html = f"""\
<div style="font-family:Inter,Helvetica,Arial,sans-serif;color:#111">
  <h2>New contact message</h2>
  <p><strong>From:</strong> {html_lib.escape(name)} &lt;{html_lib.escape(email)}&gt;</p>
  <p><strong>Subject:</strong> {html_lib.escape(subject)}</p>
  <p style="white-space:pre-wrap">{html_lib.escape(message)}</p>
</div>"""
    return send_email(CONTACT_EMAIL, f"[{APP_NAME}] {subject}", html, text=message, kind="contact")


def send_report_ready_email(email: str, report_title: str, run_id: str) -> bool:
    """Send one completion email when a report finishes."""
    clean_title = (report_title or "Research report").strip()
    subject = f"Your report {clean_title} is ready"
    report_url = f"{FRONTEND_URL.rstrip('/')}/reports/{run_id}"
    escaped_title = html_lib.escape(clean_title)
    escaped_url = html_lib.escape(report_url)
    html = f"""\
<div style="background:#0a0a0a;padding:32px;font-family:Inter,Helvetica,Arial,sans-serif">
  <div style="max-width:520px;margin:0 auto;background:#0f0f10;border:1px solid rgba(255,255,255,.1);border-radius:16px;padding:32px;color:#e5e5e5">
    <p style="margin:0 0 8px;font-size:14px;letter-spacing:0.12em;text-transform:uppercase;"><span style="color:#14b8a6;font-weight:700;">CITE</span><span style="color:#ffffff;font-weight:700;">BOLT</span></p>
    <h1 style="margin:0 0 12px;font-size:20px;color:#ffffff">Your report is ready</h1>
    <p style="margin:0 0 20px;font-size:14px;line-height:1.6;color:#b3b3b3">
      <strong style="color:#ffffff">{escaped_title}</strong> has finished generating.
    </p>
    <p style="margin:0">
      <a href="{escaped_url}" style="display:inline-block;background:#0d9488;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;padding:10px 18px;border-radius:8px;">Open report</a>
    </p>
  </div>
</div>"""
    text = f"Your report {clean_title} is ready.\n\nOpen it here: {report_url}"
    return send_email(email, subject, html, text=text)
