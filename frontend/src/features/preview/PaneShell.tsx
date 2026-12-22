/** The pane beside the chat: its place, its header bar and resizing it. What's in it varies. */

import { useState, type ReactNode } from "react";
import { PANE_WIDTH, usePreview } from "./store";

export const iconButton =
  "flex size-8 shrink-0 items-center justify-center rounded-lg text-text-muted hover:bg-surface-2 hover:text-text";

export function Note({ children }: { children: ReactNode }) {
  return (
    <div className="flex h-full items-center justify-center px-8 text-center text-[13px] text-text-muted">
      <p>{children}</p>
    </div>
  );
}

export function PaneShell({
  label,
  header,
  children,
}: {
  label: string;
  header: ReactNode;
  children: ReactNode;
}) {
  const { width, setWidth } = usePreview();
  const [dragging, setDragging] = useState(false);

  // Keep the chat at least this wide beside the pane.
  const max = () => Math.max(PANE_WIDTH.min, window.innerWidth - 420);
  const onPointerDown = (e: React.PointerEvent) => {
    e.preventDefault();
    (e.target as HTMLElement).setPointerCapture(e.pointerId);
    setDragging(true);
  };
  const onPointerMove = (e: React.PointerEvent) => {
    if (!dragging) return;
    setWidth(Math.min(max(), window.innerWidth - e.clientX));
  };

  return (
    <aside
      aria-label={label}
      // It gives way (down to 320px) before the chat gets narrower than 420px.
      style={{ width }}
      className="max-lg:!w-full relative flex min-w-[320px] shrink flex-col border-l border-surface-2 bg-bg max-lg:absolute max-lg:inset-0 max-lg:z-30"
    >
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={`Resize the ${label.toLowerCase()}`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={() => setDragging(false)}
        onDoubleClick={() => setWidth(PANE_WIDTH.default)}
        className={`absolute inset-y-0 -left-1 z-10 w-2 cursor-col-resize max-lg:hidden ${dragging ? "bg-accent/40" : "hover:bg-accent/20"}`}
      />
      <header className="@container flex h-14 shrink-0 items-center gap-1.5 px-3 shadow-[inset_0_-1px_0_var(--color-surface)]">
        {header}
      </header>
      {/* While resizing, the frame mustn't swallow the pointer. */}
      <div className={`min-h-0 flex-1 ${dragging ? "pointer-events-none select-none" : ""}`}>
        {children}
      </div>
    </aside>
  );
}
