export const DEFAULT_DOCUMENT_TITLE = "CiteBolt — research, distilled";

const NOTIFY_PREF_KEY = "citebolt-notify-when-ready";
const NOTIFIED_RUNS_KEY = "citebolt-notified-runs";

const notifiedRunsMemory = new Set<string>();
let activeFocusHandler: (() => void) | null = null;

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Ignore storage errors (private mode / quota).
  }
}

export function isBrowserNotificationSupported(): boolean {
  return typeof window !== "undefined" && "Notification" in window;
}

export function getNotifyWhenReadyChoice(): boolean {
  const stored = readStorage(NOTIFY_PREF_KEY);
  if (stored === "true") return true;
  if (stored === "false") return false;
  if (isBrowserNotificationSupported() && window.Notification.permission === "granted") {
    return true;
  }
  return false;
}

export function setNotifyWhenReadyChoice(enabled: boolean): void {
  writeStorage(NOTIFY_PREF_KEY, enabled ? "true" : "false");
}

export async function requestNotifyWhenReadyPermission(): Promise<{
  enabled: boolean;
  permission: NotificationPermission | "unsupported";
}> {
  if (!isBrowserNotificationSupported()) {
    setNotifyWhenReadyChoice(false);
    return { enabled: false, permission: "unsupported" };
  }
  if (window.Notification.permission === "granted") {
    setNotifyWhenReadyChoice(true);
    return { enabled: true, permission: "granted" };
  }
  if (window.Notification.permission === "denied") {
    setNotifyWhenReadyChoice(false);
    return { enabled: false, permission: "denied" };
  }
  const permission = await window.Notification.requestPermission();
  const enabled = permission === "granted";
  setNotifyWhenReadyChoice(enabled);
  return { enabled, permission };
}

function loadNotifiedRunIds(): string[] {
  const raw = readStorage(NOTIFIED_RUNS_KEY);
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.map((v) => String(v)) : [];
  } catch {
    return [];
  }
}

export function hasNotifiedRun(runId: string): boolean {
  if (!runId) return false;
  if (notifiedRunsMemory.has(runId)) return true;
  return loadNotifiedRunIds().includes(runId);
}

export function markRunNotified(runId: string): void {
  if (!runId) return;
  notifiedRunsMemory.add(runId);
  const existing = loadNotifiedRunIds();
  if (!existing.includes(runId)) {
    const next = [...existing, runId].slice(-50);
    writeStorage(NOTIFIED_RUNS_KEY, JSON.stringify(next));
  }
}

export function restoreDocumentTitleOnFocus(): void {
  if (typeof window === "undefined") return;
  if (activeFocusHandler) {
    window.removeEventListener("focus", activeFocusHandler);
  }
  const handler = () => {
    document.title = DEFAULT_DOCUMENT_TITLE;
    activeFocusHandler = null;
  };
  activeFocusHandler = handler;
  window.addEventListener("focus", handler, { once: true });
}

export function notifyRunTransition(opts: {
  runId: string;
  title: string;
  status: string;
  onOpen?: () => void;
}): void {
  const { runId, title, status, onOpen } = opts;
  if (!runId || hasNotifiedRun(runId)) return;
  markRunNotified(runId);

  const isFailed = status === "failed" || status === "interrupted";
  document.title = isFailed ? "❌ Report failed" : "✅ Report ready - CiteBolt";
  restoreDocumentTitleOnFocus();

  if (
    isBrowserNotificationSupported() &&
    window.Notification.permission === "granted" &&
    getNotifyWhenReadyChoice()
  ) {
    try {
      const notifTitle = title.trim() || "Research report";
      const notifBody = isFailed ? "Your report run failed" : "Your report is ready";
      const notification = new window.Notification(notifTitle, {
        body: notifBody,
        tag: `citebolt-run-${runId}`,
        silent: true,
      });
      notification.onclick = () => {
        try {
          window.focus();
        } catch {
          // Ignore focus failures in restricted contexts.
        }
        notification.close();
        if (onOpen) {
          onOpen();
        } else {
          const targetPath = isFailed ? `/runs/${runId}` : `/reports/${runId}`;
          window.location.assign(targetPath);
        }
      };
    } catch {
      // Ignore Notification constructor failures in unsupported environments.
    }
  }
}
