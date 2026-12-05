"""In-process run registry.

Each run keeps an append-only event log in memory. The SSE endpoint tails the
log, so a browser that connects late (or reconnects) still receives the whole
sequence. The database remains the source of truth for finished runs.
"""

import logging
import threading
from dataclasses import dataclass, field
from typing import Any

from app.graph import stream_pipeline

logger = logging.getLogger(__name__)


@dataclass
class ActiveRun:
    id: str
    user_id: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    cancelled: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def emit(self, event: dict[str, Any]) -> None:
        with self.lock:
            self.events.append(event)

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.events)

    def mark_cancelled(self) -> None:
        self.cancelled = True
        self.emit({"type": "error", "message": "Run cancelled."})


ACTIVE: dict[str, ActiveRun] = {}
ACTIVE_LOCK = threading.Lock()


def get_active(run_id: str) -> ActiveRun | None:
    return ACTIVE.get(run_id)


def try_reserve_run(
    run_id: str,
    user_id: str,
    max_per_user: int = 1,
    max_global: int = 3,
) -> tuple[bool, int, str]:
    """Atomically enforce per-user active run and global simultaneous run limits."""
    with ACTIVE_LOCK:
        active_runs = [r for r in ACTIVE.values() if not r.done]
        if max_per_user > 0 and user_id:
            user_active = sum(1 for r in active_runs if r.user_id == user_id)
            if user_active >= max_per_user:
                return (
                    False,
                    429,
                    "You already have an active report running. Wait for it to finish before starting another.",
                )
        if max_global > 0 and len(active_runs) >= max_global:
            return (
                False,
                503,
                "The server is busy processing other reports. Please try again later.",
            )
        ACTIVE[run_id] = ActiveRun(id=run_id, user_id=user_id)
        return True, 200, ""


def release_reservation(run_id: str) -> None:
    with ACTIVE_LOCK:
        run = ACTIVE.get(run_id)
        if run is not None and not run.events:
            ACTIVE.pop(run_id, None)


def start_run(
    run_id: str,
    initial_state: dict[str, Any],
    on_finish: Any,
    user_id: str = "",
) -> ActiveRun:
    """Start the pipeline in a daemon thread and return its event log handle."""
    with ACTIVE_LOCK:
        active = ACTIVE.get(run_id)
        if active is None or active.done:
            active = ActiveRun(id=run_id, user_id=user_id)
            ACTIVE[run_id] = active
        elif user_id and not active.user_id:
            active.user_id = user_id

    def work() -> None:
        state: dict[str, Any] = dict(initial_state)
        try:
            # Section-by-section generation when outline is provided or length is specified
            if initial_state.get("outline") or initial_state.get("length") in {"short", "standard", "long"}:
                from app.agents.section_engine import run_section_pipeline
                state = run_section_pipeline(initial_state, active.emit, lambda: active.cancelled)
            else:
                state = stream_pipeline(initial_state, active.emit)
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("Run %s failed", run_id)
            from app.errors import format_safe_error

            code, safe_msg = format_safe_error(exc, default_code="ERR_RUN_FAILED")
            state.setdefault("errors", []).append(
                {"node": "runtime", "error": safe_msg, "error_code": code}
            )
            active.emit({"type": "error", "message": safe_msg, "error_code": code})
        finally:
            try:
                on_finish(run_id, state, active.cancelled)
            except Exception:  # pragma: no cover - defensive
                logger.exception("Failed to finalise run %s", run_id)
            active.emit({"type": "complete", "run_id": run_id})
            active.done = True

    threading.Thread(target=work, name=f"run-{run_id[:8]}", daemon=True).start()
    return active


def cancel_run(run_id: str) -> bool:
    active = ACTIVE.get(run_id)
    if active is None or active.done:
        return False
    active.mark_cancelled()
    return True
