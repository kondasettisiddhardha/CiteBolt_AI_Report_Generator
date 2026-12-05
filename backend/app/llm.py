"""Shared Groq chat model.

All three agents use the same model, so it lives in one place. The model name and
API key come from the environment (GROQ_MODEL, GROQ_API_KEY, GROQ_FALLBACK_MODELS).
"""

import logging
import re
import time
from typing import Any

from app.config import GROQ_API_KEY, GROQ_FALLBACK_MODELS, GROQ_MODEL, MODEL_PRICING

logger = logging.getLogger(__name__)


class DailyTokenLimitError(Exception):
    """Raised when Groq daily token/request limits (TPD/RPD) are exceeded."""

    def __init__(self, message: str, model: str, retry_after: str | None = None):
        super().__init__(message)
        self.message = message
        self.model = model
        self.retry_after = retry_after


class ModelNotFoundError(Exception):
    """Raised when a requested model is not accessible or not found on Groq."""

    def __init__(self, message: str, model: str):
        super().__init__(message)
        self.message = message
        self.model = model


class AuthenticationError(Exception):
    """Raised when Groq API key is invalid or unauthorized (HTTP 401)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _iter_exception_chain(exc: BaseException) -> list[BaseException]:
    """Return exc and its chained causes/contexts without cycles."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__
    return chain


def _get_exception_status_code(exc: BaseException) -> int | None:
    """Return HTTP status code from exc, exc.response, or chained causes."""
    for item in _iter_exception_chain(exc):
        status = getattr(item, "status_code", None)
        if isinstance(status, int):
            return status
        resp = getattr(item, "response", None)
        if resp is not None:
            resp_status = getattr(resp, "status_code", None)
            if isinstance(resp_status, int):
                return resp_status
    return None


def _has_sdk_exception(exc: BaseException, attr_name: str) -> bool:
    """Check whether exc (or its cause chain) is an instance of groq.<attr_name> or openai.<attr_name>."""
    sdk_types: list[type[BaseException]] = []
    for mod_name in ("groq", "openai"):
        try:
            mod = __import__(mod_name)
            cls = getattr(mod, attr_name, None)
            if isinstance(cls, type) and issubclass(cls, BaseException):
                sdk_types.append(cls)
        except Exception:
            pass
    if not sdk_types:
        return False
    types_tuple = tuple(sdk_types)
    return any(isinstance(item, types_tuple) for item in _iter_exception_chain(exc))


def is_daily_limit_error(err_str: str) -> bool:
    """Distinguish per-minute (TPM/RPM) 429s from per-day (TPD/RPD) 429s."""
    lower = err_str.lower()
    return (
        "tokens per day" in lower
        or "(tpd)" in lower
        or "requests per day" in lower
        or "(rpd)" in lower
        or "daily limit" in lower
        or "tpd:" in lower
        or "rpd:" in lower
    )


def compute_cost(input_tokens: int, output_tokens: int, model: str | None = None) -> float:
    """Compute estimated USD cost from token usage."""
    chosen_model = model or GROQ_MODEL
    pricing = MODEL_PRICING.get(chosen_model, MODEL_PRICING["default"])
    cost = (input_tokens / 1_000_000.0) * pricing["input_per_million"] + (
        output_tokens / 1_000_000.0
    ) * pricing["output_per_million"]
    return round(cost, 6)


def get_llm(model: str | None = None, timeout: float = 60.0) -> Any:
    """Return the Groq chat model for the requested or default model."""
    if not GROQ_API_KEY:
        raise RuntimeError(
            "No GROQ_API_KEY found in the environment. Add it to backend/.env "
            "(get one at https://console.groq.com/keys) and restart the API."
        )

    try:
        from langchain_groq import ChatGroq
    except ImportError as exc:  # pragma: no cover - environment specific
        raise RuntimeError(
            "langchain-groq is required. Run: pip install -r requirements.txt"
        ) from exc

    chosen_model = model or GROQ_MODEL
    kwargs: dict[str, Any] = {
        "model": chosen_model,
        "api_key": GROQ_API_KEY,
        "temperature": 0.2,
        "max_tokens": 8192,
        "max_retries": 0,  # the graph handles retries with backoff
        "request_timeout": timeout,
    }
    model_lower = chosen_model.lower()
    if any(k in model_lower for k in ["gpt-oss", "deepseek-r1", "-r1", "qwq", "o1", "o3"]):
        kwargs["reasoning_effort"] = "low"

    try:
        return ChatGroq(**kwargs)
    except Exception:
        kwargs.pop("reasoning_effort", None)
        return ChatGroq(**kwargs)


def generate_text(
    prompt: str,
    temperature: float = 0.2,
    max_tokens: int = 4096,
    on_rate_limit: Any | None = None,
    model: str | None = None,
    timeout: float = 60.0,
) -> tuple[str, dict[str, int]]:
    """Generate text from LLM with token usage tracking, TPM backoff, and TPD fast-exit."""
    chosen_model = model or GROQ_MODEL
    llm = get_llm(model=chosen_model, timeout=timeout)
    llm.temperature = temperature
    llm.max_tokens = max_tokens

    last_err: Exception | None = None
    for attempt in range(1, 6):
        try:
            resp = llm.invoke(prompt)
            content = str(resp.content) if hasattr(resp, "content") else str(resp)
            usage: dict[str, int] = {}
            finish_reason = "stop"
            if hasattr(resp, "response_metadata") and resp.response_metadata:
                finish_reason = resp.response_metadata.get("finish_reason") or "stop"
            elif hasattr(resp, "additional_kwargs") and resp.additional_kwargs:
                finish_reason = resp.additional_kwargs.get("finish_reason") or "stop"

            if not content or not content.strip():
                raise RuntimeError(
                    f"Model {chosen_model} returned empty content (finish_reason={finish_reason}). "
                    "Completion tokens were likely exhausted by reasoning tokens."
                )

            if hasattr(resp, "response_metadata") and resp.response_metadata.get("token_usage"):
                tu = resp.response_metadata["token_usage"]
                usage = {
                    "input_tokens": int(tu.get("prompt_tokens", 0)),
                    "output_tokens": int(tu.get("completion_tokens", 0)),
                    "total_tokens": int(tu.get("total_tokens", 0)),
                    "finish_reason": finish_reason,
                }
            elif hasattr(resp, "usage_metadata") and resp.usage_metadata:
                tu = resp.usage_metadata
                usage = {
                    "input_tokens": int(tu.get("input_tokens", 0)),
                    "output_tokens": int(tu.get("output_tokens", 0)),
                    "total_tokens": int(tu.get("total_tokens", 0)),
                    "finish_reason": finish_reason,
                }
            else:
                usage = {
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "finish_reason": finish_reason,
                }
            return content, usage
        except Exception as exc:
            last_err = exc
            err_str = str(exc)
            err_lower = err_str.lower()
            status_code = _get_exception_status_code(exc)
            is_rate_limit = status_code == 429 or _has_sdk_exception(exc, "RateLimitError")

            # Fast-abort ONLY on real HTTP 401 status or Groq/OpenAI AuthenticationError (never on 429 or message digits)
            if not is_rate_limit and (status_code == 401 or _has_sdk_exception(exc, "AuthenticationError")):
                logger.warning("LLM authentication failed (HTTP 401, model=%s, exc=%s)", chosen_model, type(exc).__name__)
                raise AuthenticationError(
                    "Invalid Groq API key (HTTP 401). Please check server API key configuration. [ERR_LLM_AUTH]"
                ) from exc

            # Check for non-existent or inaccessible model (404)
            if not is_rate_limit and (
                status_code == 404
                or _has_sdk_exception(exc, "NotFoundError")
                or "does not exist" in err_lower
            ):
                logger.warning("LLM model unavailable (%s, exc=%s)", chosen_model, type(exc).__name__)
                raise ModelNotFoundError(
                    message=f"Model {chosen_model} is unavailable [ERR_LLM_MODEL]",
                    model=chosen_model,
                ) from exc

            # Check for per-day limits (TPD/RPD)
            if is_daily_limit_error(err_str):
                # Extract wait time if mentioned
                match = re.search(r"try again in ([0-9a-zA-Z.]+)", err_str, re.IGNORECASE)
                wait_str = match.group(1) if match else None
                # Do NOT retry in a loop for this model - exit immediately so caller can switch models or pause!
                logger.warning("Daily token limit reached for model %s", chosen_model)
                raise DailyTokenLimitError(
                    message=f"Daily token limit reached for model {chosen_model} [ERR_RATE_LIMIT]",
                    model=chosen_model,
                    retry_after=wait_str,
                ) from exc

            is_429 = is_rate_limit or "rate limit" in err_lower or "rate_limit" in err_lower
            wait_sec = min(35.0, 3.0 * (1.8 ** (attempt - 1)))
            match_sec = re.search(r"try again in ([0-9.]+)s", err_str, re.IGNORECASE)
            if match_sec:
                try:
                    wait_sec = max(wait_sec, float(match_sec.group(1)) + 1.0)
                except Exception:
                    pass

            if is_429 and on_rate_limit:
                try:
                    on_rate_limit(f"waiting for rate limit (retrying in {int(wait_sec)}s)...", wait_sec)
                except Exception:
                    pass

            time.sleep(wait_sec)

    raise last_err or RuntimeError("LLM invocation failed")
