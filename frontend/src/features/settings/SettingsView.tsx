import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useUi } from "@/app/ui";
import { ChevronLeftIcon, SidebarIcon, TrashIcon } from "@/components/icons";
import {
  createEndpoint,
  deleteEndpoint,
  testEndpoint,
  updateEndpoint,
  type EndpointInput,
  type EndpointModels,
} from "@/lib/api";
import { modelsKey, useModels } from "@/lib/models";
import { StatusDot } from "@/features/chat/ModelPicker";

const input =
  "h-[38px] w-full rounded-lg border border-border bg-bg px-3 font-mono text-[13px] text-text outline-none placeholder:font-sans placeholder:text-text-faint focus:border-text-faint";
const btn =
  "h-8 rounded-lg border border-border px-3 text-[13px] text-text-soft hover:bg-surface-2 disabled:opacity-50";

export function SettingsView() {
  const { setView, sidebarOpen, toggleSidebar } = useUi();
  return (
    <main className="flex min-w-0 flex-1 flex-col">
      <header className="flex h-14 shrink-0 items-center gap-3 px-4">
        {!sidebarOpen && (
          <button
            type="button"
            aria-label="Open sidebar"
            onClick={toggleSidebar}
            className="flex size-9 items-center justify-center rounded-lg text-text-muted hover:bg-surface"
          >
            <SidebarIcon size={18} />
          </button>
        )}
        <button
          type="button"
          onClick={() => setView("chat")}
          className="flex items-center gap-1 text-[13px] text-text-muted hover:text-text"
        >
          <ChevronLeftIcon size={14} /> Back to chat
        </button>
        <h1 className="text-[15px] font-semibold">Settings</h1>
      </header>
      <div className="flex-1 overflow-y-auto px-6 pb-16">
        <div className="mx-auto flex max-w-[900px] gap-6 pt-6">
          <aside className="hidden w-[180px] shrink-0 md:block">
            <div className="rounded-lg bg-surface px-3 py-2 text-[13.5px] font-medium">
              Endpoints
            </div>
          </aside>
          <EndpointsSection />
        </div>
      </div>
    </main>
  );
}

function EndpointsSection() {
  const { data, isLoading, error } = useModels();
  const [adding, setAdding] = useState(false);

  return (
    <section className="min-w-0 flex-1">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="font-serif text-[22px]">Endpoints</h2>
          <p className="mt-0.5 text-[13px] text-text-faint">
            Any OpenAI-compatible server. Models are detected from{" "}
            <code className="font-mono text-[12px] text-text-muted">GET /v1/models</code>.
          </p>
        </div>
        {!adding && (
          <button
            type="button"
            onClick={() => setAdding(true)}
            className="h-9 shrink-0 rounded-lg bg-accent px-3.5 text-[13px] font-medium text-white hover:brightness-110"
          >
            Add endpoint
          </button>
        )}
      </div>

      <div className="mt-4 flex flex-col gap-3">
        {adding && <AddEndpoint onDone={() => setAdding(false)} />}
        {isLoading && <p className="text-sm text-text-faint">Loading…</p>}
        {error && <p className="text-sm text-danger">Couldn't load endpoints: {error.message}</p>}
        {data?.map((e) => (
          <EndpointCard key={e.endpoint.id} entry={e} />
        ))}
        {data && data.length === 0 && !adding && (
          <div className="rounded-xl border border-dashed border-border px-5 py-8 text-center text-sm text-text-muted">
            No endpoints yet. Add your llama.cpp, LM Studio, Ollama or vLLM server, e.g.{" "}
            <code className="font-mono text-[12.5px]">http://localhost:8080/v1</code>.
          </div>
        )}
      </div>
      <p className="mt-4 text-xs text-text-faint">
        A URL without a path gets <code className="font-mono">/v1</code> added. API keys are stored
        locally and never shown again after saving.
      </p>
    </section>
  );
}

function AddEndpoint({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("http://localhost:8080/v1");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      const host = (() => {
        try {
          return new URL(baseUrl).host;
        } catch {
          return baseUrl;
        }
      })();
      await createEndpoint({
        name: name.trim() || host,
        base_url: baseUrl.trim(),
        api_key: apiKey || undefined,
      });
      await qc.invalidateQueries({ queryKey: modelsKey });
      onDone();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
      className="rounded-xl border border-border bg-card p-4"
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name">
          <input
            className={input}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. llama.cpp"
            autoFocus
          />
        </Field>
        <div className="hidden sm:block" />
        <Field label="Base URL">
          <input
            className={input}
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            required
          />
        </Field>
        <Field label="API key (optional)">
          <input
            className={input}
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder="none"
            autoComplete="off"
          />
        </Field>
      </div>
      {err && <p className="mt-3 text-[13px] text-danger">{err}</p>}
      <div className="mt-4 flex justify-end gap-2">
        <button type="button" onClick={onDone} className={btn}>
          Cancel
        </button>
        <button
          type="submit"
          disabled={busy || !baseUrl.trim()}
          className="h-8 rounded-lg bg-accent px-3 text-[13px] font-medium text-white hover:brightness-110 disabled:opacity-50"
        >
          {busy ? "Adding…" : "Add"}
        </button>
      </div>
    </form>
  );
}

function statusLine(e: EndpointModels): string {
  if (e.status === "disabled") return "Disabled";
  if (e.status === "offline") return `Unreachable · ${e.error ?? "no response"}`;
  const n = e.models.filter((m) => !m.hidden).length;
  const parts = ["Online", `${n} model${n === 1 ? "" : "s"}`];
  if (e.latency_ms != null) parts.push(`${e.latency_ms} ms`);
  if (e.server) parts.push(e.server);
  return parts.join(" · ");
}

function EndpointCard({ entry }: { entry: EndpointModels }) {
  const qc = useQueryClient();
  const ep = entry.endpoint;
  const [name, setName] = useState(ep.name);
  const [baseUrl, setBaseUrl] = useState(ep.base_url);
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState<null | "test" | "save" | "delete">(null);
  const [err, setErr] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const run = async (kind: "test" | "save" | "delete", fn: () => Promise<unknown>) => {
    setBusy(kind);
    setErr(null);
    try {
      await fn();
      await qc.invalidateQueries({ queryKey: modelsKey });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const save = (patch: EndpointInput) => void run("save", () => updateEndpoint(ep.id, patch));

  const status = entry.status;
  const visible = entry.models.filter((m) => !m.hidden);

  return (
    <div className="rounded-xl border border-surface-2 bg-card p-4">
      <div className="flex flex-wrap items-center gap-2">
        <StatusDot status={status} />
        <input
          aria-label="Endpoint name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          onBlur={() => name.trim() && name !== ep.name && save({ name: name.trim() })}
          onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          className="min-w-0 rounded-md bg-transparent px-1 text-[14.5px] font-semibold outline-none [field-sizing:content] focus:bg-bg"
        />
        <span className="min-w-0 truncate text-xs text-text-faint" title={entry.error ?? undefined}>
          {statusLine(entry)}
        </span>
        <div className="ml-auto flex items-center gap-2">
          <button
            type="button"
            className={btn}
            disabled={busy !== null || !ep.enabled}
            onClick={() => void run("test", () => testEndpoint(ep.id))}
          >
            {busy === "test" ? "Testing…" : "Test"}
          </button>
          <Toggle
            label={ep.enabled ? "Disable endpoint" : "Enable endpoint"}
            on={ep.enabled}
            onChange={(enabled) => save({ enabled })}
          />
        </div>
      </div>

      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <Field label="Base URL">
          <input
            className={input}
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            onBlur={() => baseUrl.trim() !== ep.base_url && save({ base_url: baseUrl.trim() })}
            onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          />
        </Field>
        <Field label="API key (optional)">
          <div className="flex gap-2">
            <input
              className={input}
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              onBlur={() => {
                if (apiKey) {
                  save({ api_key: apiKey });
                  setApiKey("");
                }
              }}
              onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
              placeholder={ep.has_api_key ? "•••••••• saved" : "none"}
              autoComplete="off"
            />
            {ep.has_api_key && (
              <button type="button" className={btn} onClick={() => save({ api_key: "" })}>
                Clear
              </button>
            )}
          </div>
        </Field>
      </div>

      {visible.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {visible.map((m) => (
            <span
              key={m.id}
              className="rounded-md bg-surface px-2 py-1 font-mono text-[11.5px] text-text-muted"
            >
              {m.id}
            </span>
          ))}
        </div>
      )}
      {status === "online" && visible.length === 0 && (
        <p className="mt-3 text-[13px] text-text-faint">
          The server answered but lists no chat models.
        </p>
      )}
      {status === "offline" && (
        <p className="mt-3 text-[13px] text-text-faint">
          No models detected. Check the server is running.
        </p>
      )}
      {err && <p className="mt-3 text-[13px] text-danger">{err}</p>}

      <div className="mt-3 flex justify-end">
        {confirmDelete ? (
          <div className="flex items-center gap-2 text-[13px]">
            <span className="text-text-muted">Remove “{ep.name}”?</span>
            <button type="button" className={btn} onClick={() => setConfirmDelete(false)}>
              Cancel
            </button>
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void run("delete", () => deleteEndpoint(ep.id))}
              className="h-8 rounded-lg bg-danger px-3 text-[13px] font-medium text-white hover:brightness-110"
            >
              Remove
            </button>
          </div>
        ) : (
          <button
            type="button"
            onClick={() => setConfirmDelete(true)}
            className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-[12.5px] text-text-faint hover:bg-surface hover:text-text"
          >
            <TrashIcon size={13} /> Remove
          </button>
        )}
      </div>
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-xs text-text-muted">{label}</span>
      {children}
    </label>
  );
}

function Toggle({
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
        className={`absolute top-0.5 left-0.5 size-4 rounded-full bg-text transition-transform ${on ? "translate-x-4" : ""}`}
      />
    </button>
  );
}
