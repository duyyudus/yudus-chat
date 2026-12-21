import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ChevronDownIcon } from "@/components/icons";
import { SamplingFields } from "@/features/chat/ChatSettings";
import { useSettings } from "@/features/chat/actions";
import {
  putModelOverride,
  type EndpointModels,
  type ModelCaps,
  type ModelInfo,
  type ModelOverride,
  type Params,
} from "@/lib/api";
import { formatTokens, modelsKey, useModels, useRefreshModels } from "@/lib/models";
import { btn, field, fieldInput, Toggle } from "./controls";

const CAP_LABELS: Record<keyof ModelCaps, string> = {
  tools: "Tool calling",
  vision: "Images (vision)",
  reasoning: "Thinking",
};

const yesNo = (v: boolean | null | undefined) => (v == null ? "unknown" : v ? "yes" : "no");

function emptyOverride(): ModelOverride {
  return { hidden: null, context_len: null, caps: {}, params: {} };
}

export function ModelsSection() {
  const { data, isLoading } = useModels();
  const { refresh, refreshing } = useRefreshModels();
  const online = (data ?? []).filter((e) => e.status === "online");
  return (
    <section className="flex flex-col gap-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="font-serif text-[22px]">Models</h2>
          <p className="mt-0.5 text-[13px] text-text-faint">
            What each server reports, and what you set where it's wrong or silent. Settings here sit
            between the chat defaults and a chat's own settings.
          </p>
        </div>
        <button type="button" className={btn} disabled={refreshing} onClick={() => void refresh()}>
          {refreshing ? "Refreshing…" : "Refresh"}
        </button>
      </div>
      {isLoading && <p className="text-sm text-text-faint">Loading…</p>}
      {data && online.length === 0 && (
        <p className="rounded-xl border border-dashed border-border px-5 py-8 text-center text-sm text-text-muted">
          No endpoint is online. Models show up here once one answers.
        </p>
      )}
      {online.map((e) => (
        <div key={e.endpoint.id} className="flex flex-col gap-2">
          <h3 className="flex items-baseline gap-2 text-[13px] text-text-muted">
            <span className="font-medium text-text-soft">{e.endpoint.name}</span>
            {e.server && !e.endpoint.auto_name && e.server !== e.endpoint.name && (
              <span className="text-text-faint">{e.server}</span>
            )}
          </h3>
          {e.models.map((m) => (
            <ModelRow key={m.id} entry={e} model={m} />
          ))}
        </div>
      ))}
    </section>
  );
}

function CapSelect({
  cap,
  model,
  value,
  onChange,
}: {
  cap: keyof ModelCaps;
  model: ModelInfo;
  value: boolean | undefined;
  onChange: (v: boolean | undefined) => void;
}) {
  const detected = model.detected?.[cap] ?? null;
  return (
    <label className={field}>
      {CAP_LABELS[cap]}
      <select
        value={value === undefined ? "auto" : value ? "yes" : "no"}
        onChange={(e) => onChange(e.target.value === "auto" ? undefined : e.target.value === "yes")}
        className={fieldInput}
      >
        <option value="auto">As detected ({yesNo(detected)})</option>
        <option value="yes">Yes</option>
        <option value="no">No</option>
      </select>
    </label>
  );
}

function ModelRow({ entry, model }: { entry: EndpointModels; model: ModelInfo }) {
  const qc = useQueryClient();
  const { data: settings } = useSettings();
  const [open, setOpen] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const o = model.override ?? emptyOverride();
  const [ctxText, setCtxText] = useState(o.context_len ? String(o.context_len) : "");
  const [extraText, setExtraText] = useState(
    o.params.extra_body ? JSON.stringify(o.params.extra_body, null, 2) : "",
  );
  const [instructions, setInstructions] = useState(o.params.instructions ?? "");

  const save = async (patch: Partial<ModelOverride>) => {
    setErr(null);
    try {
      await putModelOverride(entry.endpoint.id, model.id, { ...o, ...patch });
      await qc.invalidateQueries({ queryKey: modelsKey });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const setCap = (cap: keyof ModelCaps, v: boolean | undefined) => {
    const caps = { ...o.caps };
    if (v === undefined) delete caps[cap];
    else caps[cap] = v;
    void save({ caps });
  };

  const commitCtx = () => {
    const raw = ctxText.trim();
    const n = raw ? Math.round(Number(raw)) : null;
    if (n !== null && (!Number.isFinite(n) || n < 256)) {
      setErr("Context length must be a number of tokens (at least 256)");
      return;
    }
    if (n !== o.context_len) void save({ context_len: n });
  };

  const commitExtra = () => {
    const raw = extraText.trim();
    let extra: Record<string, unknown> | undefined;
    if (raw) {
      try {
        const parsed: unknown = JSON.parse(raw);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error();
        extra = parsed as Record<string, unknown>;
      } catch {
        setErr("Extra request fields must be a JSON object");
        return;
      }
    }
    if (JSON.stringify(extra) === JSON.stringify(o.params.extra_body)) return;
    const params = { ...o.params };
    if (extra) params.extra_body = extra;
    else delete params.extra_body;
    void save({ params });
  };

  const commitInstructions = () => {
    const text = instructions.trim();
    if (text === (o.params.instructions ?? "")) return;
    const params = { ...o.params };
    if (text) params.instructions = text;
    else delete params.instructions;
    void save({ params });
  };

  const textTools = o.params.text_tool_calls;
  const sampling: Params = { ...o.params };
  delete (sampling as Record<string, unknown>).extra_body;
  delete (sampling as Record<string, unknown>).text_tool_calls;
  delete (sampling as Record<string, unknown>).instructions;

  const facts = [
    model.context_len ? `${formatTokens(model.context_len)} context` : null,
    model.vision ? "vision" : null,
    model.tools === false ? "no tools" : model.tools ? "tools" : null,
    model.reasoning ? "thinking" : null,
    model.state === "not-loaded" ? "not loaded" : null,
  ].filter(Boolean);

  return (
    <div className="rounded-xl border border-border bg-card">
      <div className="flex items-center gap-3 px-4 py-3">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
        >
          <ChevronDownIcon
            size={13}
            className={`shrink-0 text-text-faint transition-transform ${open ? "" : "-rotate-90"}`}
          />
          <span
            className={`truncate font-mono text-[13px] ${model.hidden ? "text-text-faint line-through" : "text-text"}`}
          >
            {model.id}
          </span>
          {model.override && (
            <span className="shrink-0 rounded border border-border px-1 text-[10.5px] text-text-muted">
              edited
            </span>
          )}
          <span className="truncate text-[12px] text-text-faint">{facts.join(" · ")}</span>
        </button>
        <span className="text-[12px] text-text-faint">{model.hidden ? "Hidden" : "Shown"}</span>
        <Toggle
          label={model.hidden ? `Show ${model.id}` : `Hide ${model.id}`}
          on={!model.hidden}
          onChange={(shown) => {
            const auto = model.detected?.hidden ?? false;
            void save({ hidden: shown === !auto ? null : !shown });
          }}
        />
      </div>
      {open && (
        <div className="flex flex-col gap-4 border-t border-surface-2 px-4 pt-3 pb-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className={field}>
              Context length (tokens)
              <input
                aria-label="Context length"
                inputMode="numeric"
                value={ctxText}
                onChange={(e) => setCtxText(e.target.value)}
                onBlur={commitCtx}
                onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
                placeholder={
                  model.detected?.context_len
                    ? `${model.detected.context_len} (detected)`
                    : "not reported"
                }
                className={fieldInput}
              />
            </label>
            {(Object.keys(CAP_LABELS) as (keyof ModelCaps)[]).map((cap) => (
              <CapSelect
                key={cap}
                cap={cap}
                model={model}
                value={o.caps[cap]}
                onChange={(v) => setCap(cap, v)}
              />
            ))}
          </div>
          <div>
            <div className="mb-2 text-[12.5px] text-text-muted">Sampling for this model</div>
            <SamplingFields
              value={sampling}
              placeholders={settings?.params}
              onChange={(p) =>
                void save({
                  params: {
                    ...p,
                    ...(o.params.extra_body ? { extra_body: o.params.extra_body } : {}),
                    ...(textTools !== undefined ? { text_tool_calls: textTools } : {}),
                    ...(o.params.instructions ? { instructions: o.params.instructions } : {}),
                  },
                })
              }
            />
          </div>
          <label className={field}>
            Extra request fields (JSON, merged into each request)
            <textarea
              rows={3}
              value={extraText}
              onChange={(e) => setExtraText(e.target.value)}
              onBlur={commitExtra}
              placeholder='e.g. {"chat_template_kwargs": {"reasoning_effort": "high"}}'
              className="resize-y rounded-lg border border-border bg-bg px-3 py-2 font-mono text-[12.5px] text-text outline-none placeholder:text-text-faint focus:border-text-faint"
            />
          </label>
          <label className={field}>
            Read tool calls written as text
            <select
              value={textTools === undefined ? "default" : textTools ? "on" : "off"}
              onChange={(e) => {
                const params = { ...o.params };
                if (e.target.value === "default") delete params.text_tool_calls;
                else params.text_tool_calls = e.target.value === "on";
                void save({ params });
              }}
              className={fieldInput}
            >
              <option value="default">
                As in Settings › Tools ({settings?.text_tool_calls ? "on" : "off"})
              </option>
              <option value="on">On for this model</option>
              <option value="off">Off for this model</option>
            </select>
          </label>
          <label className={field}>
            Extra instructions (added to the system prompt of every chat with this model)
            <textarea
              rows={3}
              value={instructions}
              onChange={(e) => setInstructions(e.target.value)}
              onBlur={commitInstructions}
              placeholder="Only for a habit this model has, e.g. Don't use emojis. Keep answers under ten lines."
              className="resize-y rounded-lg border border-border bg-bg px-3 py-2 text-[13px] text-text outline-none placeholder:text-text-faint focus:border-text-faint"
            />
          </label>
          {model.override && (
            <div className="flex justify-end">
              <button
                type="button"
                className={btn}
                onClick={() => {
                  setCtxText("");
                  setExtraText("");
                  setInstructions("");
                  void save(emptyOverride());
                }}
              >
                Reset to detected
              </button>
            </div>
          )}
        </div>
      )}
      {err && <p className="px-4 pb-3 text-[12.5px] text-danger">{err}</p>}
    </div>
  );
}
