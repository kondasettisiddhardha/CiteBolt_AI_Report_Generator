import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { Check, Download, Loader2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { API_BASE, api } from "@/lib/api";
import { useConfirm } from "@/components/ConfirmDialog";
import { useAuth } from "@/hooks/useAuth";
import { getStoredTheme, setStoredTheme, watchSystemTheme, type ThemePreference } from "@/lib/theme";
import { REPORT_TYPES, type ReportType } from "@/components/RunComposer";

interface SettingsPayload {
  default_report_type: ReportType;
  default_export_format: "md" | "pdf" | "docx";
  theme: ThemePreference;
  notify_on_complete: boolean;
}

const THEMES: Array<{ value: ThemePreference; label: string; hint: string }> = [
  { value: "light", label: "Light", hint: "Off-white background, white cards." },
  { value: "dark", label: "Dark", hint: "Near-black, the default look." },
  { value: "system", label: "System", hint: "Follow your OS setting." },
];

const EXPORTS = [
  { value: "md", label: "Markdown" },
  { value: "pdf", label: "PDF" },
  { value: "docx", label: "Word" },
] as const;

export default function Settings() {
  const { user, logout } = useAuth();
  const { confirm } = useConfirm();
  const navigate = useNavigate();
  const [theme, setTheme] = useState<ThemePreference>(getStoredTheme);
  const [reportType, setReportType] = useState<ReportType>("auto");
  const [exportFormat, setExportFormat] = useState<"md" | "pdf" | "docx">("md");
  const [notifyOnComplete, setNotifyOnComplete] = useState<boolean>(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [exportingData, setExportingData] = useState(false);
  const [deletingAccount, setDeletingAccount] = useState(false);

  const stateRef = useRef({
    theme,
    reportType,
    exportFormat,
    notifyOnComplete,
  });
  stateRef.current = { theme, reportType, exportFormat, notifyOnComplete };

  useEffect(() => {
    api<SettingsPayload>("/api/settings")
      .then((data) => {
        setReportType(data.default_report_type);
        setExportFormat(data.default_export_format);
        setNotifyOnComplete(Boolean(data.notify_on_complete));
        const hasLocalTheme =
          typeof window !== "undefined" && window.localStorage.getItem("citebolt-theme") !== null;
        if (
          !hasLocalTheme &&
          (data.theme === "light" || data.theme === "dark" || data.theme === "system")
        ) {
          setTheme(data.theme);
          setStoredTheme(data.theme);
        }
        stateRef.current = {
          theme: hasLocalTheme ? getStoredTheme() : (data.theme ?? stateRef.current.theme),
          reportType: data.default_report_type,
          exportFormat: data.default_export_format,
          notifyOnComplete: Boolean(data.notify_on_complete),
        };
      })
      .catch((error) => {
        toast.error(error instanceof Error ? error.message : "Could not load saved settings.");
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    return watchSystemTheme(() => {
      setTheme(getStoredTheme());
    });
  }, []);

  async function persist(
    next: Partial<{
      theme: ThemePreference;
      reportType: ReportType;
      exportFormat: "md" | "pdf" | "docx";
      notifyOnComplete: boolean;
    }>,
  ): Promise<boolean> {
    const prev = stateRef.current;
    const merged = {
      theme: next.theme ?? prev.theme,
      reportType: next.reportType ?? prev.reportType,
      exportFormat: next.exportFormat ?? prev.exportFormat,
      notifyOnComplete: next.notifyOnComplete ?? prev.notifyOnComplete,
    };
    stateRef.current = merged;
    setSaving(true);
    try {
      const saved = await api<SettingsPayload>("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          theme: merged.theme,
          default_report_type: merged.reportType,
          default_export_format: merged.exportFormat,
          notify_on_complete: merged.notifyOnComplete,
        }),
      });
      setReportType(saved.default_report_type);
      setExportFormat(saved.default_export_format);
      setNotifyOnComplete(Boolean(saved.notify_on_complete));
      stateRef.current = {
        theme: merged.theme,
        reportType: saved.default_report_type,
        exportFormat: saved.default_export_format,
        notifyOnComplete: Boolean(saved.notify_on_complete),
      };
      return true;
    } catch (error) {
      setReportType(prev.reportType);
      setExportFormat(prev.exportFormat);
      setNotifyOnComplete(prev.notifyOnComplete);
      stateRef.current = {
        theme: merged.theme,
        reportType: prev.reportType,
        exportFormat: prev.exportFormat,
        notifyOnComplete: prev.notifyOnComplete,
      };
      toast.error(error instanceof Error ? error.message : "Could not save your settings.");
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function chooseTheme(value: ThemePreference) {
    setTheme(value);
    setStoredTheme(value);
    const ok = await persist({ theme: value });
    if (ok) {
      toast.success(`Theme set to ${value}`);
    }
  }

  async function deleteAll() {
    const confirmed = await confirm({
      title: "Delete all runs?",
      message: "Delete every run in this account? This cannot be undone.",
      confirmLabel: "Delete all",
      tone: "danger",
    });
    if (!confirmed) return;
    try {
      const data = await api<{ deleted: number }>("/api/runs", { method: "DELETE" });
      toast.success(`Deleted ${data.deleted} run${data.deleted === 1 ? "" : "s"}`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not delete your runs.");
    }
  }

  async function signOut() {
    await logout();
    navigate("/login");
  }

  async function downloadMyData() {
    setExportingData(true);
    try {
      const response = await fetch(`${API_BASE}/api/account/export`, {
        credentials: "include",
      });
      if (!response.ok) {
        throw new Error("Could not export your data.");
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "citebolt-my-data.json";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      toast.success("Downloaded your account data (JSON)");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not export your data.");
    } finally {
      setExportingData(false);
    }
  }

  async function deleteAccountAndData() {
    const confirmed = await confirm({
      title: "Permanently erase your account and all data",
      message:
        "This permanently deletes your user record, all runs, saved templates, settings, OTP codes, and contact messages associated with your account. Type DELETE to confirm.",
      confirmLabel: "Confirm permanent deletion",
      tone: "danger",
      requireText: "DELETE",
      inputPlaceholder: "Type DELETE",
      inputLabel: "Type DELETE to confirm account deletion",
    });
    if (!confirmed) return;
    setDeletingAccount(true);
    try {
      await api("/api/account", {
        method: "DELETE",
        body: JSON.stringify({ confirm: "DELETE" }),
      });
      await logout();
      toast.success("Your account and all stored data have been deleted.");
      navigate("/login", { replace: true });
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not delete your account.");
    } finally {
      setDeletingAccount(false);
    }
  }

  return (
    <div className="text-left">
      <div>
        <header className="mb-6">
          <p className="text-[13px] font-semibold uppercase tracking-[0.2em] text-accent">
            Preferences
          </p>
          <h1 className="mt-2 text-[28px] font-bold tracking-tight text-fg sm:text-[34px]">
            Settings
          </h1>
          <p className="mt-2 max-w-[640px] text-[16px] sm:text-[17px] leading-relaxed text-muted">
            Appearance, account and the defaults each new run starts with.
          </p>
        </header>

        <section className="mt-6 rounded-2xl border border-line bg-surface p-6">
          <h2 className="text-base font-semibold text-fg">Appearance</h2>
          <p className="mt-1 text-sm text-muted">Saved in this browser and on your account.</p>
          <div className="mt-4 grid gap-3 sm:grid-cols-3">
            {THEMES.map((option) => {
              const selected = option.value === theme;
              return (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => chooseTheme(option.value)}
                  aria-pressed={selected}
                  className={`rounded-xl border p-4 text-left transition-colors ${
                    selected ? "border-accent bg-accent-soft" : "border-line bg-bg hover:border-line-strong"
                  }`}
                >
                  <span className="flex items-center justify-between text-sm font-semibold text-fg">
                    {option.label}
                    {selected && <Check className="h-4 w-4 text-accent" aria-hidden="true" />}
                  </span>
                  <span className="mt-1 block text-xs text-muted">{option.hint}</span>
                </button>
              );
            })}
          </div>
        </section>

        <section className="mt-4 rounded-2xl border border-line bg-surface p-6">
          <h2 className="text-base font-semibold text-fg">Account & Privacy</h2>
          <p className="mt-1 text-sm text-muted">Signed in as {user?.email}</p>
          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={signOut}
              className="inline-flex h-10 items-center rounded-lg border border-line bg-card px-4 text-sm font-medium text-fg transition-colors hover:bg-accent-soft hover:border-line-strong"
            >
              Log out
            </button>
            <button
              type="button"
              onClick={downloadMyData}
              disabled={exportingData}
              className="inline-flex h-10 items-center gap-2 rounded-lg border border-line bg-card px-4 text-sm font-medium text-fg transition-colors hover:bg-accent-soft hover:border-line-strong disabled:opacity-50"
            >
              {exportingData ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
              <span>Download my data</span>
            </button>
            <button
              type="button"
              onClick={deleteAll}
              className="inline-flex h-10 items-center rounded-lg border border-red-200 bg-card px-4 text-sm font-medium text-red-700 transition-colors hover:bg-red-50 dark:border-red-500/30 dark:text-red-300 dark:hover:bg-red-500/10"
            >
              Delete all my runs
            </button>
            <button
              type="button"
              onClick={deleteAccountAndData}
              disabled={deletingAccount}
              className="inline-flex h-10 items-center gap-2 rounded-lg border border-red-300 bg-red-600/10 px-4 text-sm font-medium text-red-700 transition-colors hover:bg-red-600/20 disabled:cursor-not-allowed disabled:opacity-50 dark:border-red-500/40 dark:text-red-300"
            >
              {deletingAccount ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
              <span>Delete my account and all my data</span>
            </button>
          </div>
        </section>

        <section className="mt-4 rounded-2xl border border-line bg-surface p-6">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-fg">Defaults</h2>
            {saving && <Loader2 className="h-4 w-4 animate-spin text-muted" />}
          </div>
          {loading ? (
            <p className="mt-2 text-sm text-muted">Loading…</p>
          ) : (
            <>
              <p className="mt-1 text-sm text-muted">Applied to new runs and exports.</p>
              <div className="mt-4">
                <p className="text-xs font-medium uppercase tracking-wide text-muted">Report type</p>
                <div className="mt-2 grid gap-2 sm:grid-cols-2">
                  {REPORT_TYPES.map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      onClick={() => {
                        setReportType(option.value);
                        void persist({ reportType: option.value });
                      }}
                      className={`rounded-lg border px-3 py-2 text-left text-sm transition-colors ${
                        reportType === option.value
                          ? "border-accent bg-accent-soft text-fg"
                          : "border-line bg-bg text-muted hover:text-fg"
                      }`}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="mt-4">
                <p className="text-xs font-medium uppercase tracking-wide text-muted">Export format</p>
                <div className="mt-2 flex flex-wrap gap-2">
                  {EXPORTS.map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      onClick={() => {
                        setExportFormat(option.value);
                        void persist({ exportFormat: option.value });
                      }}
                      className={`rounded-lg border px-3 py-1.5 text-sm transition-colors ${
                        exportFormat === option.value
                          ? "border-accent bg-accent-soft text-fg"
                          : "border-line bg-bg text-muted hover:text-fg"
                      }`}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="mt-4 border-t border-line pt-4">
                <p className="text-xs font-medium uppercase tracking-wide text-muted">Notifications</p>
                <div className="mt-2 flex items-center justify-between gap-4">
                  <div>
                    <p className="text-sm font-medium text-fg">Email me when a report is ready</p>
                    <p className="text-xs text-muted">Send a one-time email notification when generation finishes.</p>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={notifyOnComplete}
                    onClick={async () => {
                      const next = !notifyOnComplete;
                      setNotifyOnComplete(next);
                      const ok = await persist({ notifyOnComplete: next });
                      if (ok) {
                        toast.success(next ? "Completion emails enabled" : "Completion emails paused");
                      }
                    }}
                    className={`inline-flex h-7 w-12 shrink-0 items-center rounded-full border p-0.5 transition-colors ${
                      notifyOnComplete
                        ? "border-accent bg-accent justify-end"
                        : "border-line bg-bg justify-start"
                    }`}
                  >
                    <span className="h-5 w-5 rounded-full bg-white shadow-sm" />
                  </button>
                </div>
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  );
}
