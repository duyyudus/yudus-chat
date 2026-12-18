import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useUi } from "@/app/ui";
import {
  ChevronLeftIcon,
  GlobeIcon,
  PageIcon,
  SidebarIcon,
  TrashIcon,
  WrenchIcon,
} from "@/components/icons";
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
import { forgetChats, saveSettings, useSettings, useTools } from "@/features/chat/actions";
import { CommitTextarea, SamplingFields } from "@/features/chat/ChatSettings";
import { deleteAllChats, listChats, type SearchSettings } from "@/lib/api";
import { buttonDanger, buttonSecondary, Modal } from "@/components/Dialog";

const SECTIONS = [
  { id: "endpoints", label: "Endpoints" },
  { id: "tools", label: "Tools" },
  { id: "defaults", label: "Chat defaults" },
  { id: "data", label: "Appearance & data" },
] as const;
type Section = (typeof SECTIONS)[number]["id"];

const input =
  "h-[38px] w-full rounded-lg border border-border bg-bg px-3 font-mono text-[13px] text-text outline-none placeholder:font-sans placeholder:text-text-faint focus:border-text-faint";
const btn =
  "h-8 rounded-lg border border-border px-3 text-[13px] text-text-soft hover:bg-surface-2 disabled:opacity-50";

export function SettingsView() {
  const { setView, sidebarOpen, toggleSidebar } = useUi();
  const [section, setSection] = useState<Section>("endpoints");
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
          <aside className="hidden w-[180px] shrink-0 flex-col gap-0.5 md:flex">
            {SECTIONS.map((sec) => (
              <button
                key={sec.id}
                type="button"
                aria-current={section === sec.id ? "page" : undefined}
                onClick={() => setSection(sec.id)}
                className="rounded-lg px-3 py-2 text-left text-[13.5px] text-text-muted hover:bg-surface aria-[current=page]:bg-surface aria-[current=page]:font-medium aria-[current=page]:text-text"
              >
                {sec.label}
              </button>
            ))}
          </aside>
          <div className="min-w-0 flex-1">
            <div className="mb-4 flex gap-1 md:hidden">
              {SECTIONS.map((sec) => (
                <button
                  key={sec.id}
                  type="button"
                  aria-current={section === sec.id ? "page" : undefined}
                  onClick={() => setSection(sec.id)}
                  className="rounded-lg px-2.5 py-1.5 text-[13px] text-text-muted aria-[current=page]:bg-surface aria-[current=page]:text-text"
                >
                  {sec.label}
                </button>
              ))}
            </div>
            {section === "endpoints" && <EndpointsSection />}
            {section === "tools" && <ToolsSection />}
            {section === "defaults" && <DefaultsSection />}
            {section === "data" && <DataSection />}
          </div>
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

function SectionHeading({ title, sub }: { title: string; sub: string }) {
  return (
    <div>
      <h2 className="font-serif text-[22px]">{title}</h2>
      <p className="mt-0.5 text-[13px] text-text-faint">{sub}</p>
    </div>
  );
}

function SettingRow({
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

const REGIONS: [string, string][] = [
  ["wt-wt", "No region"],
  ["us-en", "United States"],
  ["uk-en", "United Kingdom"],
  ["ca-en", "Canada"],
  ["au-en", "Australia"],
  ["in-en", "India"],
  ["de-de", "Germany"],
  ["fr-fr", "France"],
  ["es-es", "Spain"],
  ["it-it", "Italy"],
  ["nl-nl", "Netherlands"],
  ["br-pt", "Brazil"],
  ["jp-jp", "Japan"],
  ["kr-kr", "Korea"],
  ["cn-zh", "China"],
  ["tw-tzh", "Taiwan"],
  ["vn-vi", "Vietnam"],
  ["ru-ru", "Russia"],
];

const field = "flex flex-col gap-1.5 text-[12px] text-text-muted";
const fieldInput =
  "h-[38px] w-full rounded-lg border border-border bg-bg px-3 text-[13.5px] text-text outline-none focus:border-text-faint";

/** A number input that saves on blur or Enter, clamped to [min, max]. */
function CommitNumber({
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

const TOOL_ICONS: Record<string, typeof GlobeIcon> = {
  web_search: GlobeIcon,
  fetch_page: PageIcon,
};

function ToolsSection() {
  const { data: settings, error } = useSettings();
  const { data: tools } = useTools();
  const [err, setErr] = useState<string | null>(null);

  const save = (patch: Parameters<typeof saveSettings>[0]) => {
    setErr(null);
    saveSettings(patch).catch((e: unknown) => setErr(e instanceof Error ? e.message : String(e)));
  };

  if (!settings) return error ? <p className="text-sm text-danger">{error.message}</p> : null;
  const search = settings.search;
  const saveSearch = (patch: Partial<SearchSettings>) => save({ search: { ...search, ...patch } });

  return (
    <section className="flex flex-col gap-4">
      <SectionHeading
        title="Tools"
        sub="Sent to the model as OpenAI function definitions. The composer toggles which ones a chat can use."
      />
      {(tools ?? []).map((t) => {
        const Icon = TOOL_ICONS[t.name] ?? WrenchIcon;
        const available = settings.tools_enabled[t.name] ?? true;
        return (
          <div
            key={t.name}
            className="flex flex-col gap-3 rounded-xl border border-border bg-card px-4 py-3.5"
          >
            <div className="flex items-start gap-3">
              <span className="flex size-9 shrink-0 items-center justify-center rounded-[9px] bg-surface">
                <Icon size={17} className="text-accent" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2 text-[14.5px] font-semibold">
                  {t.name}
                  {t.name === "web_search" && (
                    <span className="rounded-md bg-accent/14 px-1.5 py-0.5 text-[11.5px] font-medium text-[#F2C2AC]">
                      keyless
                    </span>
                  )}
                </div>
                <div className="mt-0.5 text-[13px] leading-normal text-text-muted">
                  {t.name === "fetch_page"
                    ? "Reads a URL as clean Markdown, in pages of about 12k characters. Blocks private and loopback addresses."
                    : t.name === "web_search"
                      ? "Metasearch over public engines; returns titles, links and snippets the model can cite."
                      : t.description}
                </div>
              </div>
              <Toggle
                label={`Enable ${t.name}`}
                on={available}
                onChange={(v) =>
                  save({ tools_enabled: { ...settings.tools_enabled, [t.name]: v } })
                }
              />
            </div>
            {t.name === "web_search" && (
              <>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <label className={field}>
                    Results per search
                    <CommitNumber
                      label="Results per search"
                      value={search.max_results}
                      min={1}
                      max={10}
                      onCommit={(v) => saveSearch({ max_results: v })}
                    />
                  </label>
                  <label className={field}>
                    Region
                    <select
                      value={search.region}
                      onChange={(e) => saveSearch({ region: e.target.value })}
                      className={fieldInput}
                    >
                      {REGIONS.map(([code, name]) => (
                        <option key={code} value={code}>
                          {name} ({code})
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className={field}>
                    Safe search
                    <select
                      value={search.safesearch}
                      onChange={(e) =>
                        saveSearch({ safesearch: e.target.value as SearchSettings["safesearch"] })
                      }
                      className={fieldInput}
                    >
                      <option value="on">Strict</option>
                      <option value="moderate">Moderate</option>
                      <option value="off">Off</option>
                    </select>
                  </label>
                </div>
                <div className="text-[12.5px] text-text-muted">
                  Engines, tried in order:{" "}
                  <span className="text-text-soft">DuckDuckGo, Mojeek</span> and Wikipedia (when a
                  region is set), then Google, Yahoo and Startpage as fallback. No API key.
                </div>
              </>
            )}
          </div>
        );
      })}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className={field}>
          Max tool rounds per reply
          <CommitNumber
            label="Max tool rounds per reply"
            value={settings.max_tool_rounds}
            min={1}
            max={50}
            onCommit={(v) => save({ max_tool_rounds: v })}
          />
        </label>
        <label className={field}>
          Tool result limit (characters)
          <CommitNumber
            label="Tool result limit (characters)"
            value={settings.tool_result_limit}
            min={1000}
            max={200000}
            onCommit={(v) => save({ tool_result_limit: v })}
          />
        </label>
      </div>
      <SettingRow
        title="Read tool calls written as text"
        sub="For models or servers that write <tool_call>{…}</tool_call> in the reply instead of real tool calls. Leave off unless a model needs it."
      >
        <Toggle
          label="Read tool calls written as text"
          on={settings.text_tool_calls}
          onChange={(v) => save({ text_tool_calls: v })}
        />
      </SettingRow>
      {err && <p className="text-sm text-danger">{err}</p>}
    </section>
  );
}

function DefaultsSection() {
  const { data: settings, error } = useSettings();
  const [err, setErr] = useState<string | null>(null);

  const save = (patch: Parameters<typeof saveSettings>[0]) => {
    setErr(null);
    saveSettings(patch).catch((e: unknown) => setErr(e instanceof Error ? e.message : String(e)));
  };

  return (
    <section className="flex flex-col gap-4">
      <SectionHeading
        title="Chat defaults"
        sub="Used by every chat that doesn't set its own (chat settings, top right of a chat)."
      />
      {error && <p className="text-sm text-danger">{error.message}</p>}
      {settings && (
        <>
          <label className="flex flex-col gap-1.5 rounded-xl border border-border bg-card px-4 py-3.5">
            <span className="text-[14px]">System prompt</span>
            <span className="text-[12.5px] text-text-faint">
              <code className="font-mono">{"{date}"}</code> becomes today's date.
            </span>
            <CommitTextarea
              value={settings.system_prompt}
              onCommit={(text) => save({ system_prompt: text })}
              placeholder="None"
              className="mt-1.5 resize-y rounded-lg border border-border bg-bg px-3 py-2 text-[13.5px] leading-relaxed text-text outline-none placeholder:text-text-faint focus:border-text-faint"
            />
          </label>
          <div className="rounded-xl border border-border bg-card px-4 py-3.5">
            <div className="text-[14px]">Sampling</div>
            <div className="mt-0.5 mb-3 text-[12.5px] text-text-faint">
              Empty fields are left to the server (or the model's own defaults).
            </div>
            <SamplingFields value={settings.params} onChange={(p) => save({ params: p })} />
          </div>
          <SettingRow
            title="Name chats automatically"
            sub="After the first reply, the model writes a short title for the chat."
          >
            <Toggle
              label="Name chats automatically"
              on={settings.auto_title}
              onChange={(v) => save({ auto_title: v })}
            />
          </SettingRow>
        </>
      )}
      {err && <p className="text-sm text-danger">{err}</p>}
    </section>
  );
}

function DataSection() {
  const { data: settings } = useSettings();
  const [deleting, setDeleting] = useState(false);
  return (
    <section className="flex flex-col gap-4">
      <SectionHeading
        title="Appearance & data"
        sub="Chats are stored on this computer only. Theme and font settings arrive later."
      />
      {settings && (
        <SettingRow
          title="Ask before leaving a temporary chat"
          sub="Temporary chats are deleted when you leave them."
        >
          <Toggle
            label="Ask before leaving a temporary chat"
            on={settings.confirm_temp_leave}
            onChange={(v) => void saveSettings({ confirm_temp_leave: v })}
          />
        </SettingRow>
      )}
      <SettingRow
        title="Delete all chats"
        sub="Every saved chat and all its replies. This can't be undone."
      >
        <button type="button" className={buttonDanger} onClick={() => setDeleting(true)}>
          Delete all
        </button>
      </SettingRow>
      {deleting && <DeleteAllDialog onClose={() => setDeleting(false)} />}
    </section>
  );
}

const DELETE_ALL_PHRASE = "delete all";

function DeleteAllDialog({ onClose }: { onClose: () => void }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<number | null>(null);

  const run = async () => {
    setBusy(true);
    setErr(null);
    try {
      const ids = (await listChats()).map((c) => c.id);
      const { deleted } = await deleteAllChats();
      forgetChats(ids);
      setDone(deleted);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal onClose={() => !busy && onClose()} labelledBy="delete-all-title">
      <h2 id="delete-all-title" className="text-[17px] font-semibold">
        Delete all chats?
      </h2>
      {done === null ? (
        <>
          <p className="mt-2 text-[14px] leading-relaxed text-text-muted">
            Every saved chat and all its replies will be deleted from this computer. This can't be
            undone. Type <span className="font-mono text-text">{DELETE_ALL_PHRASE}</span> to
            confirm.
          </p>
          <input
            autoFocus
            aria-label={`Type ${DELETE_ALL_PHRASE} to confirm`}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            className="mt-4 h-10 w-full rounded-lg border border-border bg-bg px-3 font-mono text-[14px] text-text outline-none focus:border-text-faint"
          />
          {err && <p className="mt-2 text-[13px] text-danger">{err}</p>}
          <div className="mt-5 flex justify-end gap-2">
            <button type="button" className={buttonSecondary} onClick={onClose} disabled={busy}>
              Cancel
            </button>
            <button
              type="button"
              className={buttonDanger}
              disabled={busy || typed.trim().toLowerCase() !== DELETE_ALL_PHRASE}
              onClick={() => void run()}
            >
              Delete all chats
            </button>
          </div>
        </>
      ) : (
        <>
          <p className="mt-2 text-[14px] text-text-muted">
            Deleted {done} chat{done === 1 ? "" : "s"}.
          </p>
          <div className="mt-5 flex justify-end">
            <button type="button" className={buttonSecondary} onClick={onClose}>
              Close
            </button>
          </div>
        </>
      )}
    </Modal>
  );
}
