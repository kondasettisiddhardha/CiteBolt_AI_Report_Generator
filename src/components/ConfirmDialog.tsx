import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { AlertTriangle } from "lucide-react";

export interface ConfirmOptions {
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "default" | "danger";
  requireText?: string;
  inputPlaceholder?: string;
  inputLabel?: string;
}

export interface PromptOptions extends Omit<ConfirmOptions, "requireText"> {
  defaultValue?: string;
}

interface DialogState {
  mode: "confirm" | "prompt";
  options: ConfirmOptions & { defaultValue?: string };
  resolve: (value: boolean | string | null) => void;
}

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "default" | "danger";
  requireText?: string;
  inputPlaceholder?: string;
  inputLabel?: string;
  promptMode?: boolean;
  defaultValue?: string;
  onConfirm: (value?: string) => void;
  onCancel: () => void;
}

export function ConfirmDialog({
  open,
  title,
  message,
  confirmLabel,
  cancelLabel = "Cancel",
  tone = "default",
  requireText,
  inputPlaceholder,
  inputLabel,
  promptMode = false,
  defaultValue = "",
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const titleId = useId();
  const descId = useId();
  const inputId = useId();

  const dialogRef = useRef<HTMLDivElement>(null);
  const backdropRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  const [inputValue, setInputValue] = useState(defaultValue);

  useEffect(() => {
    if (open) {
      setInputValue(promptMode ? defaultValue : "");
    }
  }, [open, promptMode, defaultValue]);

  const hasInput = Boolean(requireText) || promptMode;
  const isConfirmDisabled = Boolean(requireText && inputValue !== requireText);

  useEffect(() => {
    if (!open) return;

    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;

    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    const rafId = window.requestAnimationFrame(() => {
      if (hasInput && inputRef.current) {
        inputRef.current.focus();
        if (promptMode) {
          inputRef.current.select();
        }
      } else if (tone === "danger") {
        cancelRef.current?.focus();
      } else {
        confirmRef.current?.focus();
      }
    });

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCancel();
        return;
      }

      if (event.key === "Tab" && dialogRef.current) {
        const focusables = Array.from(
          dialogRef.current.querySelectorAll<HTMLElement>(
            'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [href], [tabindex]:not([tabindex="-1"])',
          ),
        );
        if (focusables.length === 0) {
          event.preventDefault();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (event.shiftKey) {
          if (active === first || !dialogRef.current.contains(active)) {
            event.preventDefault();
            last.focus();
          }
        } else if (active === last || !dialogRef.current.contains(active)) {
          event.preventDefault();
          first.focus();
        }
        return;
      }

      if (event.key === "Enter") {
        const active = document.activeElement;
        if (active === cancelRef.current || active === confirmRef.current) {
          return;
        }
        if (hasInput) {
          if (!isConfirmDisabled) {
            event.preventDefault();
            onConfirm(inputValue);
          }
          return;
        }
        if (tone !== "danger") {
          event.preventDefault();
          onConfirm();
        }
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      window.cancelAnimationFrame(rafId);
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = prevOverflow;
      previousFocusRef.current?.focus();
    };
  }, [open, tone, hasInput, promptMode, isConfirmDisabled, inputValue, onConfirm, onCancel]);

  if (!open) return null;

  const resolvedConfirmLabel =
    confirmLabel ?? (tone === "danger" ? "Delete" : promptMode ? "Save" : "Confirm");

  return (
    <div
      ref={backdropRef}
      onMouseDown={(event) => {
        if (event.target === backdropRef.current) {
          onCancel();
        }
      }}
      className="animate-dialog-backdrop fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]"
    >
      <div
        ref={dialogRef}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descId}
        className="animate-dialog-panel w-full max-w-md rounded-2xl border border-line bg-card p-6 text-left text-fg shadow-xl"
      >
        <div className="flex items-start gap-3">
          {tone === "danger" && (
            <span className="mt-0.5 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-red-500/10 text-red-600 dark:text-red-400">
              <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            </span>
          )}
          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="text-base font-semibold tracking-tight text-fg">
              {title}
            </h2>
            <p id={descId} className="mt-1.5 text-sm leading-relaxed text-muted">
              {message}
            </p>
          </div>
        </div>

        {hasInput && (
          <div className="mt-4">
            {inputLabel && (
              <label htmlFor={inputId} className="mb-1.5 block text-xs font-medium text-muted">
                {inputLabel}
              </label>
            )}
            <input
              id={inputId}
              ref={inputRef}
              type="text"
              value={inputValue}
              onChange={(event) => setInputValue(event.target.value)}
              placeholder={inputPlaceholder ?? (requireText ? `Type ${requireText}` : undefined)}
              aria-label={inputLabel ?? title}
              className="h-10 w-full rounded-lg border border-line bg-surface px-3 text-sm text-fg placeholder:text-muted focus:border-accent focus:outline-none focus:ring-2 focus:ring-ring"
            />
          </div>
        )}

        <div className="mt-6 flex flex-wrap justify-end gap-2.5">
          <button
            ref={cancelRef}
            type="button"
            onClick={onCancel}
            className="inline-flex h-10 items-center justify-center rounded-lg border border-line bg-surface px-4 text-sm font-medium text-fg transition-colors hover:border-line-strong hover:bg-accent-soft motion-reduce:transition-none"
          >
            {cancelLabel}
          </button>
          <button
            ref={confirmRef}
            type="button"
            disabled={isConfirmDisabled}
            onClick={() => onConfirm(hasInput ? inputValue : undefined)}
            className={`inline-flex h-10 items-center justify-center rounded-lg px-4 text-sm font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-50 motion-reduce:transition-none ${
              tone === "danger"
                ? "bg-red-600 text-white hover:bg-red-700 dark:bg-red-600 dark:hover:bg-red-500"
                : "bg-primary text-primary-fg hover:opacity-90"
            }`}
          >
            {resolvedConfirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

interface ConfirmContextValue {
  confirm: (options: ConfirmOptions) => Promise<boolean>;
  prompt: (options: PromptOptions) => Promise<string | null>;
}

const ConfirmContext = createContext<ConfirmContextValue | null>(null);

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [dialog, setDialog] = useState<DialogState | null>(null);
  const activeDialogRef = useRef<DialogState | null>(null);
  activeDialogRef.current = dialog;

  const confirm = useCallback((options: ConfirmOptions): Promise<boolean> => {
    if (activeDialogRef.current) {
      activeDialogRef.current.resolve(activeDialogRef.current.mode === "prompt" ? null : false);
    }
    return new Promise<boolean>((resolve) => {
      setDialog({
        mode: "confirm",
        options,
        resolve: (val) => resolve(Boolean(val)),
      });
    });
  }, []);

  const prompt = useCallback((options: PromptOptions): Promise<string | null> => {
    if (activeDialogRef.current) {
      activeDialogRef.current.resolve(activeDialogRef.current.mode === "prompt" ? null : false);
    }
    return new Promise<string | null>((resolve) => {
      setDialog({
        mode: "prompt",
        options,
        resolve: (val) => resolve(typeof val === "string" ? val : null),
      });
    });
  }, []);

  const handleConfirm = useCallback((value?: string) => {
    const current = activeDialogRef.current;
    if (!current) return;
    setDialog(null);
    if (current.mode === "prompt") {
      current.resolve(value ?? "");
    } else {
      current.resolve(true);
    }
  }, []);

  const handleCancel = useCallback(() => {
    const current = activeDialogRef.current;
    if (!current) return;
    setDialog(null);
    current.resolve(current.mode === "prompt" ? null : false);
  }, []);

  return (
    <ConfirmContext.Provider value={{ confirm, prompt }}>
      {children}
      <ConfirmDialog
        open={Boolean(dialog)}
        title={dialog?.options.title ?? ""}
        message={dialog?.options.message ?? ""}
        confirmLabel={dialog?.options.confirmLabel}
        cancelLabel={dialog?.options.cancelLabel}
        tone={dialog?.options.tone ?? "default"}
        requireText={dialog?.options.requireText}
        inputPlaceholder={dialog?.options.inputPlaceholder}
        inputLabel={dialog?.options.inputLabel}
        promptMode={dialog?.mode === "prompt"}
        defaultValue={dialog?.options.defaultValue}
        onConfirm={handleConfirm}
        onCancel={handleCancel}
      />
    </ConfirmContext.Provider>
  );
}

export function useConfirm(): ConfirmContextValue {
  const ctx = useContext(ConfirmContext);
  if (!ctx) {
    throw new Error("useConfirm must be used inside <ConfirmProvider>");
  }
  return ctx;
}
