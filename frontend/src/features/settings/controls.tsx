/** Form controls shared by the Settings sections. */

import { useState } from "react";

export const input =
  "h-[38px] w-full rounded-lg border border-border bg-bg px-3 font-mono text-[13px] text-text outline-none placeholder:font-sans placeholder:text-text-faint focus:border-text-faint";
export const btn =
  "h-8 rounded-lg border border-border px-3 text-[13px] text-text-soft hover:bg-surface-2 disabled:opacity-50";

export const field = "flex flex-col gap-1.5 text-[12px] text-text-muted";
export const fieldInput =
  "h-[38px] w-full rounded-lg border border-border bg-bg px-3 text-[13.5px] text-text outline-none focus:border-text-faint";

/** A number input that saves on blur or Enter, clamped to [min, max]. */
export function CommitNumber({
  value,
  min,
  max,
  onCommit,
  label,
}: {
  value: number;
  min: number;
  max: number;
  onCommit: (v: number) => void;
  label: string;
}) {
  const [text, setText] = useState(String(value));
  const [prev, setPrev] = useState(value);
  if (prev !== value) {
    setPrev(value);
    setText(String(value));
  }
  const commit = () => {
    const n = Math.round(Number(text));
    if (!text.trim() || !Number.isFinite(n)) return setText(String(value));
    const v = Math.min(max, Math.max(min, n));
    setText(String(v));
    if (v !== value) onCommit(v);
  };
  return (
    <input
      aria-label={label}
      inputMode="numeric"
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => e.key === "Enter" && commit()}
      className={fieldInput}
    />
  );
}

export function Toggle({
  on,
  onChange,
  label,
}: {
  on: boolean;
  onChange: (v: boolean) => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      onClick={() => onChange(!on)}
      className={`relative h-5 w-9 rounded-full transition-colors ${on ? "bg-accent" : "bg-surface-2"}`}
    >
      <span
        className={`absolute top-0.5 left-0.5 size-4 rounded-full bg-white shadow-sm transition-transform ${on ? "translate-x-4" : ""}`}
      />
    </button>
  );
}

export function SettingRow({
  title,
  sub,
  children,
}: {
  title: string;
  sub: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-4 rounded-xl border border-border bg-card px-4 py-3.5">
      <div className="min-w-0">
        <div className="text-[14px]">{title}</div>
        <div className="mt-0.5 text-[12.5px] text-text-faint">{sub}</div>
      </div>
      {children}
    </div>
  );
}
