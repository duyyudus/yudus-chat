import { useEffect, useMemo, useRef, useState } from "react";
import { CheckIcon, SearchIcon } from "@/components/icons";
import { formatTokens, useModels, visibleModels } from "@/lib/models";
import type { Selection } from "./store";

/** The models of every online endpoint, with a filter. Arrow keys, Enter, Esc. */
export function ModelList({
  selected,
  onPick,
  onClose,
}: {
  selected: Selection | null;
  onPick: (s: Selection) => void;
  onClose: () => void;
}) {
  const { data } = useModels();
  const [filter, setFilter] = useState("");
  const filterRef = useRef<HTMLInputElement>(null);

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

  const [active, setActive] = useState(() =>
    Math.max(
      0,
      flat.findIndex(
        (o) => o.endpointId === selected?.endpointId && o.modelId === selected?.modelId,
      ),
    ),
  );
  useEffect(() => filterRef.current?.focus(), []);

  const pick = (i: number) => {
    const o = flat[i];
    if (o) onPick(o);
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
      onClose();
    }
  };

  const offline = (data ?? []).filter((e) => e.status === "offline");

  return (
    <div onKeyDown={onKeyDown}>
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
              {!g.entry.endpoint.auto_name && (
                <span className="truncate font-mono text-text-faint">
                  {g.entry.endpoint.base_url}
                </span>
              )}
            </div>
            {g.models.map((m, mi) => {
              const i = g.start + mi;
              const isSelected =
                selected?.endpointId === g.entry.endpoint.id && selected?.modelId === m.id;
              return (
                <button
                  key={m.id}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onClick={() => pick(i)}
                  onMouseMove={() => setActive(i)}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13.5px] ${
                    i === active ? "bg-surface-2" : ""
                  }`}
                >
                  <span
                    className={`flex-1 truncate ${m.state === "not-loaded" ? "text-text-muted" : ""}`}
                  >
                    {m.id}
                  </span>
                  {m.state === "not-loaded" && (
                    <span className="shrink-0 text-[11.5px] text-text-faint">not loaded</span>
                  )}
                  {m.context_len && (
                    <span className="text-[11.5px] text-text-muted">
                      {formatTokens(m.context_len)}
                    </span>
                  )}
                  {isSelected && <CheckIcon size={14} className="text-accent" />}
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
    </div>
  );
}
