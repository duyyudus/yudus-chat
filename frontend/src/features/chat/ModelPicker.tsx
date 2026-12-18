import { useEffect, useMemo, useRef, useState } from "react";
import { useUi } from "@/app/ui";
import { CheckIcon, ChevronDownIcon, RefreshIcon, SearchIcon } from "@/components/icons";
import { findModel, formatTokens, useModels, useRefreshModels, visibleModels } from "@/lib/models";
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
  const [filter, setFilter] = useState("");
  const [active, setActive] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const filterRef = useRef<HTMLInputElement>(null);

  const current = findModel(data, selection?.endpointId, selection?.modelId);

  const groups = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return (data ?? [])
      .filter((e) => e.status === "online")
      .map((e) => ({
        entry: e,
        models: visibleModels(e).filter((m) => !q || m.id.toLowerCase().includes(q)),
      }))
      .filter((g) => g.models.length > 0)
      .map((g, gi, all) => ({
        ...g,
        start: all.slice(0, gi).reduce((n, x) => n + x.models.length, 0),
      }));
  }, [data, filter]);
  const flat = useMemo(
    () =>
      groups.flatMap((g) =>
        g.models.map((m) => ({ endpointId: g.entry.endpoint.id, modelId: m.id })),
      ),
    [groups],
  );

  useEffect(() => {
    if (!open) return;
    filterRef.current?.focus();
    const onDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const toggle = () => {
    if (!open) {
      setFilter("");
      const i = flat.findIndex(
        (o) => o.endpointId === selection?.endpointId && o.modelId === selection?.modelId,
      );
      setActive(Math.max(0, i));
    }
    setOpen(!open);
  };

  const pick = (i: number) => {
    const o = flat[i];
    if (!o) return;
    select(o);
    setOpen(false);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => Math.min(flat.length - 1, a + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(0, a - 1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      pick(active);
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  };

  const offline = (data ?? []).filter((e) => e.status === "offline");

  return (
    <div className="relative" ref={rootRef}>
      <button
        type="button"
        onClick={toggle}
        aria-haspopup="listbox"
        aria-expanded={open}
        className="flex h-[38px] items-center gap-2 rounded-[10px] px-3 text-[15px] font-medium hover:bg-surface"
      >
        <StatusDot status={current ? "online" : "unknown"} />
        <span className="max-w-[40vw] truncate">
          {current ? current.model.id : "Choose a model"}
        </span>
        {current && (
          <span className="text-xs font-normal text-text-faint">{current.entry.endpoint.name}</span>
        )}
        <ChevronDownIcon size={14} className="text-text-muted" />
      </button>

      {open && (
        <div
          className="absolute top-11 left-0 z-20 w-[380px] max-w-[calc(100vw-32px)] rounded-xl border border-border bg-surface p-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.45)]"
          onKeyDown={onKeyDown}
        >
          <label className="mb-1 flex h-[34px] items-center gap-2 rounded-lg bg-bg px-2.5 text-text-faint">
            <SearchIcon size={14} />
            <input
              ref={filterRef}
              aria-label="Filter models"
              placeholder="Filter models"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value);
                setActive(0);
              }}
              className="min-w-0 flex-1 bg-transparent text-sm text-text outline-none placeholder:text-text-faint"
            />
          </label>
          <div role="listbox" aria-label="Detected models" className="max-h-[50vh] overflow-y-auto">
            {groups.map((g) => (
              <div key={g.entry.endpoint.id}>
                <div className="flex justify-between gap-3 px-2.5 pt-2 pb-1 text-xs text-text-muted">
                  <span>{g.entry.endpoint.name}</span>
                  <span className="truncate font-mono text-text-faint">
                    {g.entry.endpoint.base_url}
                  </span>
                </div>
                {g.models.map((m, mi) => {
                  const i = g.start + mi;
                  const selected =
                    selection?.endpointId === g.entry.endpoint.id && selection?.modelId === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      role="option"
                      aria-selected={selected}
                      onClick={() => pick(i)}
                      onMouseMove={() => setActive(i)}
                      className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13.5px] ${
                        i === active ? "bg-surface-2" : ""
                      }`}
                    >
                      <span className="flex-1 truncate">{m.id}</span>
                      {m.context_len && (
                        <span className="text-[11.5px] text-text-muted">
                          {formatTokens(m.context_len)}
                        </span>
                      )}
                      {selected && <CheckIcon size={14} className="text-accent" />}
                    </button>
                  );
                })}
              </div>
            ))}
            {groups.length === 0 && (
              <p className="px-2.5 py-3 text-[13px] text-text-faint">
                {filter ? "No models match." : "No models detected. Add or check an endpoint."}
              </p>
            )}
            {offline.length > 0 && (
              <p className="px-2.5 pt-2 pb-1 text-xs text-text-faint">
                Unreachable: {offline.map((e) => e.endpoint.name).join(", ")}
              </p>
            )}
          </div>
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
