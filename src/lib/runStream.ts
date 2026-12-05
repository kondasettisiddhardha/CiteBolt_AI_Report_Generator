export const MAX_SSE_RECONNECTS = 3;
export const SSE_RECONNECT_BASE_MS = 1000;
export const SSE_RECONNECT_MAX_MS = 8000;
export const POLL_INTERVAL_WHILE_SSE_MS = 4000;
export const POLL_INTERVAL_FALLBACK_MS = 2500;

export function getSseReconnectDelayMs(attempt: number): number {
  const safeAttempt = Math.max(0, Math.floor(attempt));
  return Math.min(SSE_RECONNECT_MAX_MS, SSE_RECONNECT_BASE_MS * Math.pow(2, safeAttempt));
}

export function isTerminalRunStatus(status?: string | null): boolean {
  if (!status) return false;
  const low = status.toLowerCase();
  return (
    low === "completed" ||
    low === "completed_with_warnings" ||
    low === "failed" ||
    low === "interrupted" ||
    low.includes("pause")
  );
}

export function isReadyReportStatus(status?: string | null): boolean {
  return status === "completed" || status === "completed_with_warnings";
}
