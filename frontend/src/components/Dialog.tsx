import { useEffect, useRef, useState, type ReactNode } from "react";
import { useUi, type ConfirmRequest } from "@/app/ui";

/** A centered modal with a dimmed backdrop. Esc and a click outside close it. */
export function Modal({
  onClose,
  labelledBy,
  children,
  width = 420,
}: {
  onClose: () => void;
  labelledBy: string;
  children: ReactNode;
  width?: number;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
        style={{ width }}
        className="max-w-full rounded-2xl border border-border bg-surface p-6 shadow-[0_24px_64px_rgba(0,0,0,0.5)]"
      >
        {children}
      </div>
    </div>
  );
}

export const buttonSecondary =
  "h-9 rounded-[10px] border border-border px-4 text-[13.5px] text-text-soft hover:bg-surface-2 disabled:opacity-50";
export const buttonDanger =
  "h-9 rounded-[10px] bg-[#c9553f] px-4 text-[13.5px] font-medium text-white hover:brightness-110 disabled:opacity-50";
export const buttonPrimary =
  "h-9 rounded-[10px] bg-accent px-4 text-[13.5px] font-medium text-on-accent hover:brightness-110 disabled:opacity-50";

/** The app's single confirm dialog, driven by `useUi().askConfirm`. */
export function ConfirmDialog() {
  const req = useUi((s) => s.confirm);
  const seq = useUi((s) => s.confirmSeq);
  return req ? <ConfirmBody key={seq} req={req} /> : null;
}

function ConfirmBody({ req }: { req: ConfirmRequest }) {
  const close = useUi((s) => s.closeConfirm);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [dontAsk, setDontAsk] = useState(false);
  const confirmRef = useRef<HTMLButtonElement>(null);

  useEffect(() => confirmRef.current?.focus(), []);

  const confirm = async () => {
    setBusy(true);
    setErr(null);
    try {
      req.dontAskAgain?.(dontAsk);
      await req.onConfirm();
      close();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  return (
    <Modal onClose={() => !busy && close()} labelledBy="confirm-title">
      <h2 id="confirm-title" className="text-[17px] font-semibold">
        {req.title}
      </h2>
      <p className="mt-2 text-[14px] leading-relaxed text-text-muted">{req.body}</p>
      {req.dontAskAgain && (
        <label className="mt-4 flex items-center gap-2 text-[13px] text-text-muted">
          <input
            type="checkbox"
            checked={dontAsk}
            onChange={(e) => setDontAsk(e.target.checked)}
            className="size-4 accent-accent"
          />
          Don't ask again
        </label>
      )}
      {err && <p className="mt-3 text-[13px] text-danger">{err}</p>}
      <div className="mt-6 flex justify-end gap-2">
        <button type="button" className={buttonSecondary} onClick={close} disabled={busy}>
          Cancel
        </button>
        <button
          ref={confirmRef}
          type="button"
          className={req.danger ? buttonDanger : buttonPrimary}
          onClick={() => void confirm()}
          disabled={busy}
        >
          {req.confirmLabel}
        </button>
      </div>
    </Modal>
  );
}

/** A small popover menu anchored to its trigger. Closes on outside click and Esc. */
export function Menu({
  open,
  onClose,
  className = "",
  children,
}: {
  open: boolean;
  onClose: () => void;
  className?: string;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    // Deferred so the click that opened the menu doesn't close it.
    const t = setTimeout(() => document.addEventListener("mousedown", onDown));
    window.addEventListener("keydown", onKey);
    return () => {
      clearTimeout(t);
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div
      ref={ref}
      role="menu"
      className={`absolute z-30 min-w-[180px] rounded-xl border border-border bg-surface p-1 shadow-[0_12px_32px_rgba(0,0,0,0.45)] ${className}`}
    >
      {children}
    </div>
  );
}

export function MenuItem({
  onClick,
  danger,
  disabled,
  children,
}: {
  onClick: () => void;
  danger?: boolean;
  disabled?: boolean;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      onClick={onClick}
      disabled={disabled}
      className={`flex h-9 w-full items-center gap-2.5 rounded-lg px-2.5 text-left text-[13.5px] whitespace-nowrap hover:bg-surface-2 disabled:pointer-events-none disabled:opacity-40 ${
        danger ? "text-[#e0796a]" : "text-text-soft"
      }`}
    >
      {children}
    </button>
  );
}
