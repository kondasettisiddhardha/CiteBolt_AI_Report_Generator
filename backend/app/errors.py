"""User-safe error formatting and sanitization helpers."""

import re

_UNSAFE_PATTERNS = (
    re.compile(r"traceback", re.IGNORECASE),
    re.compile(r'file\s+"', re.IGNORECASE),
    re.compile(r"\berror\s+code:\s*\d+", re.IGNORECASE),
    re.compile(r"\borg_[a-zA-Z0-9]+"),
    re.compile(r"\bgsk_[a-zA-Z0-9]+"),
    re.compile(r"\btvly-[a-zA-Z0-9-]+"),
    re.compile(r"\bre_[a-zA-Z0-9]+"),
    re.compile(r"\bxkeysib-[a-zA-Z0-9-]+"),
    re.compile(r"\bbearer\s+\S+", re.IGNORECASE),
    re.compile(r"\bsk-[a-zA-Z0-9]+"),
)

_SAFE_MESSAGES: dict[str, str] = {
    "ERR_LLM_AUTH": "Invalid Groq API key (HTTP 401). Please check the server API key configuration. [ERR_LLM_AUTH]",
    "ERR_LLM_MODEL": "The configured AI model is currently unavailable. [ERR_LLM_MODEL]",
    "ERR_RATE_LIMIT": "Daily AI token limit reached. Saved progress has been preserved. [ERR_RATE_LIMIT]",
    "ERR_TIMEOUT": "The request timed out while processing the report. [ERR_TIMEOUT]",
    "ERR_SEARCH": "Web search failed while gathering sources. Please try again shortly. [ERR_SEARCH]",
    "ERR_FINALISE": "Failed to finalise the report from saved sections. [ERR_FINALISE]",
    "ERR_EXPORT": "Export failed. Please try another format or try again later. [ERR_EXPORT]",
    "ERR_PIPELINE": "The report pipeline stopped unexpectedly. [ERR_PIPELINE]",
    "ERR_INTERNAL": "An unexpected internal error occurred. [ERR_INTERNAL]",
    "ERR_RUN_FAILED": "The report run failed unexpectedly. [ERR_RUN_FAILED]",
}


def format_safe_error(
    exc: BaseException | str | None,
    *,
    default_code: str = "ERR_RUN_FAILED",
) -> tuple[str, str]:
    """Map an internal exception to a short (error_code, user_safe_message) pair."""
    if exc is None:
        code = default_code if default_code in _SAFE_MESSAGES else "ERR_RUN_FAILED"
        return code, _SAFE_MESSAGES[code]

    cls_name = type(exc).__name__ if isinstance(exc, BaseException) else ""
    raw = str(exc)
    low = raw.lower()

    if cls_name == "AuthenticationError" or "ERR_LLM_AUTH" in raw or "http 401" in low:
        return "ERR_LLM_AUTH", _SAFE_MESSAGES["ERR_LLM_AUTH"]
    if cls_name == "ModelNotFoundError" or "ERR_LLM_MODEL" in raw:
        return "ERR_LLM_MODEL", _SAFE_MESSAGES["ERR_LLM_MODEL"]
    if cls_name == "DailyTokenLimitError" or "ERR_RATE_LIMIT" in raw:
        return "ERR_RATE_LIMIT", _SAFE_MESSAGES["ERR_RATE_LIMIT"]
    if isinstance(exc, TimeoutError) or "timeout" in cls_name.lower() or "ERR_TIMEOUT" in raw:
        return "ERR_TIMEOUT", _SAFE_MESSAGES["ERR_TIMEOUT"]
    if "search provider" in low or "tavily" in low or "duckduckgo" in low:
        return "ERR_SEARCH", _SAFE_MESSAGES["ERR_SEARCH"]

    code = default_code if default_code in _SAFE_MESSAGES else "ERR_RUN_FAILED"
    return code, _SAFE_MESSAGES[code]


def sanitize_error_text(text: str | None, *, default_code: str = "ERR_RUN_FAILED") -> str:
    """Ensure a stored or streamed error message contains no secrets, org IDs, or traces."""
    raw = (text or "").strip()
    if not raw:
        return "No report was produced. [ERR_RUN_FAILED]"
    if "\n" in raw or len(raw) > 220 or any(pat.search(raw) for pat in _UNSAFE_PATTERNS):
        _, safe = format_safe_error(raw, default_code=default_code)
        return safe
    return raw
