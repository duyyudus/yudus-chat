import { useEffect, useRef, useState } from "react";
import { useUi } from "@/app/ui";
import { ChevronDownIcon, RefreshIcon } from "@/components/icons";
import { findModel, useModels, useRefreshModels } from "@/lib/models";
import { ModelList } from "./ModelList";
import { useSelection } from "./store";

export function StatusDot({ status }: { status: "online" | "offline" | "disabled" | "unknown" }) {
  const color =
    status === "online" ? "bg-online" : status === "offline" ? "bg-warn" : "bg-text-faint";
  return <span className={`size-2 shrink-0 rounded-full ${color}`} aria-hidden="true" />;
}

export function ModelPicker() {
  const { data } = useModels();
  const { refresh, refreshing } = useRefreshModels();
  const { selection, select } = useSelection();
  const setView = useUi((s) => s.setView);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const current = findModel(data, selection?.endpointId, selection?.modelId);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  return (
    <div className="relative min-w-0" ref={rootRef}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-haspopup="listbox"
        aria-expanded={open}
        data-tip={current ? `${current.model.id} · ${current.entry.endpoint.name}` : undefined}
        className="flex h-[38px] max-w-full items-center gap-2 rounded-[10px] px-3 text-[15px] font-medium hover:bg-surface"
      >
        <StatusDot
          status={current && current.model.state !== "not-loaded" ? "online" : "unknown"}
        />
        <span className="max-w-[420px] min-w-0 truncate">
          {current ? current.model.id : "Choose a model"}
        </span>
        {current && (
          // Gets the room the name leaves, and goes when the header is narrow.
          <span className="min-w-0 flex-[1_1_0%] truncate text-left text-xs font-normal text-text-faint @max-[720px]:hidden">
            {current.entry.endpoint.name}
            {current.model.state === "not-loaded" && " · not loaded"}
          </span>
        )}
        <ChevronDownIcon size={14} className="shrink-0 text-text-muted" />
      </button>

      {open && (
        <div className="absolute top-11 left-0 z-20 w-[380px] max-w-[calc(100vw-32px)] rounded-xl border border-border bg-surface p-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.45)]">
          <ModelList
            selected={selection}
            onPick={(o) => {
              select(o);
              setOpen(false);
            }}
            onClose={() => setOpen(false)}
          />
          <div className="mt-1.5 flex gap-1.5 border-t border-border pt-1.5">
            <button
              type="button"
              onClick={() => void refresh()}
              disabled={refreshing}
              className="flex h-[34px] flex-1 items-center justify-center gap-1.5 rounded-lg text-[13px] text-text-soft hover:bg-surface-2 disabled:opacity-60"
            >
              <RefreshIcon size={14} className={refreshing ? "animate-spin" : ""} />
              {refreshing ? "Refreshing…" : "Refresh models"}
            </button>
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                setView("settings");
              }}
              className="flex h-[34px] flex-1 items-center justify-center rounded-lg text-[13px] text-text-soft hover:bg-surface-2"
            >
              Manage endpoints
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
