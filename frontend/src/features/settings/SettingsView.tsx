import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useUi } from "@/app/ui";
import { ZoomButton } from "@/app/ZoomButton";
import {
  CalculatorIcon,
  ChevronLeftIcon,
  CodeIcon,
  TerminalIcon,
  BookIcon,
  FolderIcon,
  GlobeIcon,
  ImageIcon,
  PageIcon,
  SidebarIcon,
  TrashIcon,
  WidgetIcon,
  WrenchIcon,
} from "@/components/icons";
import {
  useAppearance,
  CHAT_WIDTHS,
  REPLY_SIZES,
  type ReplyFont,
  type Palette,
  type SideCorner,
  type Theme,
} from "@/app/appearance";
import { MOD } from "@/app/shortcuts";
import {
  createEndpoint,
  deleteEndpoint,
  exportBackup,
  getHealth,
  importBackup,
  modelsAt,
  scanEndpoints,
  testEndpoint,
  updateEndpoint,
  type EndpointInput,
  type EndpointKind,
  type EndpointModels,
  type ImportReport,
  type ScanResult,
} from "@/lib/api";
import { isDesktop, saveUrl } from "@/lib/desktop";
import { chatsKey } from "@/lib/queryClient";
import { findModel, modelsKey, useModels } from "@/lib/models";
import { StatusDot } from "@/features/chat/ModelPicker";
import { useSelection } from "@/features/chat/store";
import { forgetChats, saveSettings, useSettings, useTools } from "@/features/chat/actions";
import { CommitTextarea, SamplingFields } from "@/features/chat/ChatSettings";
import { deleteAllChats, listChats, type SearchSettings, type ToolInfo } from "@/lib/api";
import { buttonDanger, buttonSecondary, Modal } from "@/components/Dialog";
import { btn, CommitNumber, field, fieldInput, input, SettingRow, Toggle } from "./controls";
import { enableNotifications, useNotify } from "@/features/chat/notify";
import { McpSection } from "./McpServers";
import { ModelField } from "./ModelField";
import { ModelsSection } from "./ModelsSection";
import { BrowserToolsCard } from "./BrowserTool";
import { CommandToolOptions } from "./CommandTool";
import { SkillsList } from "./SkillsList";
import { PythonToolOptions } from "./PythonTool";
import { SearchKeyFields } from "./SearchKeys";

const SECTIONS = [
  { id: "endpoints", label: "Endpoints" },
  { id: "models", label: "Models" },
  { id: "tools", label: "Tools" },
  { id: "defaults", label: "Chat defaults" },
  { id: "data", label: "Appearance & data" },
] as const;
type Section = (typeof SECTIONS)[number]["id"];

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
          className="flex shrink-0 items-center gap-1 text-[13px] text-text-muted hover:text-text"
        >
          <ChevronLeftIcon size={14} /> Back to chat
        </button>
        <h1 className="text-[15px] font-semibold">Settings</h1>
        <div className="ml-auto flex min-w-0 items-center gap-3">
          <AppVersion />
          <ZoomButton />
        </div>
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
            {section === "models" && <ModelsSection />}
            {section === "tools" && <ToolsSection />}
            {section === "defaults" && <DefaultsSection />}
            {section === "data" && <DataSection />}
          </div>
        </div>
      </div>
    </main>
  );
}

function AppVersion() {
  const { data } = useQuery({
    queryKey: ["health"],
    queryFn: ({ signal }) => getHealth(signal),
    // Settings opened again after an update and restart must show the new one.
    staleTime: 0,
  });
  if (!data) return null;
  return (
    <span className="truncate text-[12px] text-text-muted select-text">
      v{data.version}
      {data.build && ` · build ${data.build}`}
    </span>
  );
}

function ScanPanel({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const [found, setFound] = useState<ScanResult[] | null>(null);
  const [busy, setBusy] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [adding, setAdding] = useState<string | null>(null);

  const scan = async () => {
    setBusy(true);
    setErr(null);
    try {
      setFound((await scanEndpoints()).found);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    let live = true;
    scanEndpoints()
      .then((r) => live && setFound(r.found))
      .catch((e: unknown) => live && setErr(e instanceof Error ? e.message : String(e)))
      .finally(() => live && setBusy(false));
    return () => {
      live = false;
    };
  }, []);

  const add = async (r: ScanResult) => {
    setAdding(r.base_url);
    setErr(null);
    try {
      await createEndpoint({ base_url: r.base_url });
      await qc.invalidateQueries({ queryKey: modelsKey });
      setFound(
        (cur) => cur?.map((f) => (f.base_url === r.base_url ? { ...f, added: true } : f)) ?? null,
      );
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setAdding(null);
    }
  };

  return (
    <div className="rounded-xl border border-border bg-card p-4">
      <div className="flex items-center justify-between gap-3">
        <div className="text-[14px]">Servers on this computer</div>
        <div className="flex gap-2">
          <button type="button" className={btn} disabled={busy} onClick={() => void scan()}>
            {busy ? "Scanning…" : "Scan again"}
          </button>
          <button type="button" className={btn} onClick={onClose}>
            Close
          </button>
        </div>
      </div>
      <p className="mt-0.5 text-[12.5px] text-text-faint">
        Looks for OpenAI-compatible servers on the usual ports: 8080 and 8001 (llama.cpp), 1234 (LM
        Studio), 11434 (Ollama), 8000 (vLLM), 5000 (TabbyAPI), 5001 (KoboldCpp).
      </p>
      {found && found.length === 0 && !busy && (
        <p className="mt-3 text-[13px] text-text-muted">Nothing answered. Is the server running?</p>
      )}
      {found && found.length > 0 && (
        <ul className="mt-3 flex flex-col gap-2">
          {found.map((r) => (
            <li
              key={r.base_url}
              className="flex items-center gap-3 rounded-lg border border-surface-2 bg-bg px-3 py-2"
            >
              <StatusDot status="online" />
              <div className="min-w-0 flex-1">
                <div className="text-[13.5px]">
                  {r.server}{" "}
                  <span className="font-mono text-[12px] text-text-faint">{r.base_url}</span>
                </div>
                <div className="truncate text-[12px] text-text-faint">
                  {r.needs_key
                    ? "Needs an API key"
                    : `${r.models.length} model${r.models.length === 1 ? "" : "s"}${r.models.length ? ": " + r.models.join(", ") : ""}`}
                </div>
              </div>
              {r.added ? (
                <span className="text-[12.5px] text-text-faint">Added</span>
              ) : (
                <button
                  type="button"
                  disabled={adding !== null}
                  onClick={() => void add(r)}
                  className="h-8 rounded-lg bg-accent px-3 text-[13px] font-medium text-on-accent hover:brightness-110 disabled:opacity-50"
                >
                  {adding === r.base_url ? "Adding…" : "Add"}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {err && <p className="mt-3 text-[13px] text-danger">{err}</p>}
    </div>
  );
}

const KINDS: [EndpointKind, string][] = [
  ["auto", "Detect automatically"],
  ["llamacpp", "llama.cpp"],
  ["lmstudio", "LM Studio"],
  ["ollama", "Ollama"],
  ["vllm", "vLLM"],
  ["tabbyapi", "TabbyAPI"],
  ["generic", "Other (OpenAI API only)"],
];

function EndpointsSection() {
  const { data, isLoading, error } = useModels();
  const [adding, setAdding] = useState(false);
  const [scanning, setScanning] = useState(false);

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
        <div className="flex shrink-0 gap-2">
          {!scanning && (
            <button
              type="button"
              onClick={() => setScanning(true)}
              className="h-9 rounded-lg border border-border px-3.5 text-[13px] text-text-soft hover:bg-surface-2"
            >
              Scan localhost
            </button>
          )}
          {!adding && (
            <button
              type="button"
              onClick={() => setAdding(true)}
              className="h-9 rounded-lg bg-accent px-3.5 text-[13px] font-medium text-on-accent hover:brightness-110"
            >
              Add endpoint
            </button>
          )}
        </div>
      </div>

      <div className="mt-4 flex flex-col gap-3">
        {scanning && <ScanPanel onClose={() => setScanning(false)} />}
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
        locally and never shown again after saving. With models chosen, only those are offered in
        chats.
      </p>
    </section>
  );
}

function AddEndpoint({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("http://localhost:8080/v1");
  const [apiKey, setApiKey] = useState("");
  const [models, setModels] = useState<string[]>([]);
  // What the list was opened for: the server isn't asked at every letter of its URL.
  const [asked, setAsked] = useState<{ url: string; key: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const listed = useQuery({
    queryKey: ["models-at", asked],
    queryFn: () => modelsAt(asked!.url, asked!.key || undefined),
    enabled: asked !== null,
    retry: false,
    gcTime: 0, // it has the API key
  });

  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      await createEndpoint({
        name: name.trim(),
        base_url: baseUrl.trim(),
        api_key: apiKey || undefined,
        models,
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
            placeholder="Automatic (server and address)"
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
        <ModelField
          value={models}
          onChange={setModels}
          onOpen={() => {
            const now = { url: baseUrl.trim(), key: apiKey };
            if (listed.data?.ok && asked?.url === now.url && asked.key === now.key) return;
            setAsked(now);
            if (asked?.url === now.url && asked.key === now.key) void listed.refetch();
          }}
          models={listed.data?.models ?? []}
          message={
            listed.isFetching
              ? "Loading…"
              : (listed.data?.error ?? listed.error?.message ?? "The server lists no models.")
          }
        />
      </div>
      {err && <p className="mt-3 text-[13px] text-danger">{err}</p>}
      <div className="mt-4 flex justify-end gap-2">
        <button type="button" onClick={onDone} className={btn}>
          Cancel
        </button>
        <button
          type="submit"
          disabled={busy || !baseUrl.trim()}
          className="h-8 rounded-lg bg-accent px-3 text-[13px] font-medium text-on-accent hover:brightness-110 disabled:opacity-50"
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
  if (e.server && !e.endpoint.auto_name) parts.push(e.server);
  return parts.join(" · ");
}

function EndpointCard({ entry }: { entry: EndpointModels }) {
  const qc = useQueryClient();
  const ep = entry.endpoint;
  // Only while it's being edited: an automatic name changes with the URL and the server.
  const [nameDraft, setNameDraft] = useState<string | null>(null);
  const [baseUrl, setBaseUrl] = useState(ep.base_url);
  const [apiKey, setApiKey] = useState("");
  // Until they are saved. Changes are saved one after another, skipping those already outdated.
  const [modelsDraft, setModelsDraft] = useState<string[] | null>(null);
  const newestModels = useRef<string[]>(null);
  const savingModels = useRef(Promise.resolve());
  const [busy, setBusy] = useState<null | "test" | "save" | "delete">(null);
  const [err, setErr] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const run = async (kind: "test" | "save" | "delete", fn: () => Promise<unknown>) => {
    setBusy(kind);
    setErr(null);
    try {
      await fn();
      await qc.invalidateQueries({ queryKey: modelsKey });
      return true;
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      return false;
    } finally {
      setBusy(null);
    }
  };

  const save = (patch: EndpointInput) => void run("save", () => updateEndpoint(ep.id, patch));

  const saveName = async () => {
    if (nameDraft !== null && nameDraft.trim() !== ep.name) {
      await run("save", () => updateEndpoint(ep.id, { name: nameDraft.trim() }));
    }
    setNameDraft(null);
  };

  const saveModels = (models: string[]) => {
    setModelsDraft(models);
    newestModels.current = models;
    savingModels.current = savingModels.current.then(async () => {
      if (newestModels.current !== models) return;
      const saved = await run("save", () => updateEndpoint(ep.id, { models }));
      if (newestModels.current !== models) return;
      setModelsDraft(null);
      // Chats go on with a chosen one, if they were to use one that is now hidden.
      const { selection, select } = useSelection.getState();
      const first = models[0];
      if (!saved || !first || selection?.endpointId !== ep.id) return;
      const data = qc.getQueryData<EndpointModels[]>(modelsKey);
      if (findModel(data, ep.id, selection.modelId)?.model.hidden !== false) {
        select({ endpointId: ep.id, modelId: first });
      }
    });
  };

  const status = entry.status;
  const visible = entry.models.filter((m) => !m.hidden);
  // The chosen ones are shown with their field.
  const unchosen = visible.filter((m) => !(modelsDraft ?? ep.models).includes(m.id));

  return (
    <div className="rounded-xl border border-surface-2 bg-card p-4">
      <div className="flex flex-wrap items-center gap-2">
        <StatusDot status={status} />
        <input
          aria-label="Endpoint name"
          data-tip="Click to rename. Leave it empty to name it after the server and address."
          placeholder="Automatic"
          value={nameDraft ?? ep.name}
          onChange={(e) => setNameDraft(e.target.value)}
          onBlur={() => void saveName()}
          onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          className="min-w-0 rounded-md bg-transparent px-1 text-[14.5px] font-semibold outline-none [field-sizing:content] placeholder:text-text-faint hover:bg-surface-2 focus:bg-bg"
        />
        <span
          className="min-w-0 truncate text-xs text-text-faint"
          data-tip={entry.error ?? undefined}
        >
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
        <Field label="Server type">
          <select
            value={ep.kind}
            onChange={(e) => save({ kind: e.target.value as EndpointKind })}
            className={fieldInput}
          >
            {KINDS.map(([k, label]) => (
              <option key={k} value={k}>
                {label}
                {k === "auto" && entry.server ? ` (found ${entry.server})` : ""}
              </option>
            ))}
          </select>
        </Field>
        <ModelField
          value={modelsDraft ?? ep.models}
          onChange={saveModels}
          models={entry.models}
          message={
            status === "disabled"
              ? "Enable the endpoint to list its models."
              : (entry.error ?? "The server lists no models.")
          }
        />
      </div>

      {status === "online" && !!entry.unlisted?.length && (
        <p className="mt-3 text-[13px] text-warn">
          The server doesn't list {entry.unlisted.map((m) => `“${m}”`).join(", ")}. Used as typed.
        </p>
      )}
      {unchosen.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {unchosen.map((m) => (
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
              className="h-8 rounded-lg bg-danger px-3 text-[13px] font-medium text-on-danger hover:brightness-110"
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

function SectionHeading({ title, sub }: { title: string; sub: string }) {
  return (
    <div>
      <h2 className="font-serif text-[22px]">{title}</h2>
      <p className="mt-0.5 text-[13px] text-text-faint">{sub}</p>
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

const TOOL_ICONS: Record<string, typeof GlobeIcon> = {
  web_search: GlobeIcon,
  fetch_page: PageIcon,
  run_python: CodeIcon,
  run_command: TerminalIcon,
  skill: BookIcon,
  draw: ImageIcon,
  widget: WidgetIcon,
  calculate: CalculatorIcon,
};

const TOOL_TEXT: Record<string, string> = {
  web_search:
    "Metasearch over public engines; returns titles, links and snippets the model can cite.",
  fetch_page:
    "Reads a web page as clean Markdown, or a PDF's text, in pages of about 12k characters. Blocks private and loopback addresses.",
  todo_write:
    "Keeps a task list for longer work, pinned above the message box. Not in temporary chats.",
  question:
    "Lets the model ask you something in the middle of its work, with answers to pick from. Not in temporary chats.",
  task: "Lets the model send helpers to look things up in the folder or on the web and report back, several at a time, so the chat's context stays free. They only read, and never change anything.",
  draw: "Draws diagrams, infographics and illustrations as SVG. Scripts and outside links are taken out; models that take images see the result.",
  widget:
    "Shows a small interactive page in the reply, like a calculator with sliders. It runs in a sandbox, with no access to the app, your files or the internet.",
  calculate:
    "Works out Excel formulas, by themselves or on a workbook in the working folder or attached to the chat, so the model needn't do sums in its head. It only reads, and runs no code.",
  run_python:
    "Runs a snippet in a separate Python process with a time limit and returns its output. Not a sandbox, so it asks before each run.",
  skill:
    "Loads a skill's instructions when a request fits it. Only given to the model when there's a skill to load.",
  run_command:
    "Runs one shell command in the chat's working folder (tests, builds, git) with a time limit and returns its output. Not in temporary chats. Not a sandbox, so it asks before each run, except for git commands that only read.",
};

/** The file tools, as one card: they come and go together, and only in chats with a folder. */
function FileToolsCard({
  tools,
  onChange,
}: {
  tools: ToolInfo[];
  onChange: (on: boolean) => void;
}) {
  if (tools.length === 0) return null;
  const on = tools.some((t) => t.available);
  const asking = tools.filter((t) => t.needs_approval).map((t) => t.name);
  return (
    <div className="flex items-start gap-3 rounded-xl border border-border bg-card px-4 py-3.5">
      <span className="flex size-9 shrink-0 items-center justify-center rounded-[9px] bg-surface">
        <FolderIcon size={17} className="text-accent" />
      </span>
      <div className="min-w-0 flex-1">
        <div className="text-[14.5px] font-semibold">File tools</div>
        <div className="mt-0.5 text-[13px] leading-normal text-text-muted">
          In every chat but temporary ones: {tools.map((t) => t.name).join(", ")}. They can only
          reach files in that folder.
          {asking.length > 0 &&
            ` Whether ${asking.join(", ")} ask before a change is set per chat, in its Tools menu; in a new chat the model decides.`}
        </div>
      </div>
      <Toggle label="Enable the file tools" on={on} onChange={onChange} />
    </div>
  );
}

function ToolsSection() {
  const { data: settings, error } = useSettings();
  const { data: tools } = useTools();
  const [err, setErr] = useState<string | null>(null);

  const saveAsync = async (patch: Parameters<typeof saveSettings>[0]) => {
    setErr(null);
    try {
      await saveSettings(patch);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };
  const save = (patch: Parameters<typeof saveSettings>[0]) => void saveAsync(patch);

  if (!settings) return error ? <p className="text-sm text-danger">{error.message}</p> : null;
  const search = settings.search;
  const saveSearch = (patch: Partial<SearchSettings>) => save({ search: { ...search, ...patch } });

  return (
    <section className="flex flex-col gap-4">
      <SectionHeading
        title="Tools"
        sub="Sent to the model as OpenAI function definitions. The composer toggles which ones a chat can use."
      />
      {(tools ?? [])
        .filter((t) => !t.server && !t.group)
        .map((t) => {
          const Icon = TOOL_ICONS[t.name] ?? WrenchIcon;
          const available = t.available;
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
                      <span className="rounded-md bg-accent/14 px-1.5 py-0.5 text-[11.5px] font-medium text-accent-soft">
                        no key needed
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 text-[13px] leading-normal text-text-muted">
                    {TOOL_TEXT[t.name] ?? t.description}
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
                  <SearchKeyFields />
                  <div className="text-[12.5px] text-text-muted">
                    Tried in order:{" "}
                    <span className="text-text-soft">DuckDuckGo, Yahoo and Mojeek</span>, then
                    Startpage. They sometimes refuse automated searches. If they find almost
                    nothing, the search goes to Exa (only with a key), then Tavily, and last to
                    Wikipedia and Grokipedia. Tavily also works without a key, but only for a few
                    searches at a time. Your keys use your own credits.
                  </div>
                </>
              )}
              {t.name === "run_python" && available && (
                <PythonToolOptions settings={settings} save={save} />
              )}
              {t.name === "run_command" && available && (
                <CommandToolOptions settings={settings} save={save} />
              )}
              {t.name === "skill" && available && <SkillsList settings={settings} save={save} />}
            </div>
          );
        })}
      <BrowserToolsCard
        tools={(tools ?? []).filter((t) => t.group === "Browser")}
        settings={settings}
        save={save}
      />
      <FileToolsCard
        tools={(tools ?? []).filter((t) => t.group === "Files")}
        onChange={(on) =>
          save({
            tools_enabled: {
              ...settings.tools_enabled,
              ...Object.fromEntries(
                (tools ?? []).filter((t) => t.group === "Files").map((t) => [t.name, on]),
              ),
            },
          })
        }
      />
      <McpSection settings={settings} save={saveAsync} />
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className={field}>
          Max tool rounds, temporary chats
          <CommitNumber
            label="Max tool rounds, temporary chats"
            value={settings.max_tool_rounds}
            min={1}
            max={50}
            onCommit={(v) => save({ max_tool_rounds: v })}
          />
        </label>
        <label className={field}>
          Max tool rounds per reply
          <CommitNumber
            label="Max tool rounds per reply"
            value={settings.max_folder_rounds}
            min={1}
            max={500}
            onCommit={(v) => save({ max_folder_rounds: v })}
          />
        </label>
        <label className={field}>
          Helper agents at once
          <CommitNumber
            label="Helper agents at once"
            value={settings.helpers_at_once}
            min={1}
            max={8}
            onCommit={(v) => save({ helpers_at_once: v })}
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
          <div className="rounded-xl border border-border bg-card px-4 py-3.5">
            <div className="text-[14px]">Waiting for the model</div>
            <div className="mt-0.5 mb-3 text-[12.5px] text-text-faint">
              A reply fails if the server sends nothing for this long. The first token can be slow
              while a model loads or reads a long prompt.
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className={field}>
                Until the first token (seconds)
                <CommitNumber
                  label="Until the first token (seconds)"
                  value={settings.timeouts.first_token}
                  min={10}
                  max={3600}
                  onCommit={(v) => save({ timeouts: { ...settings.timeouts, first_token: v } })}
                />
              </label>
              <label className={field}>
                Between chunks after that (seconds)
                <CommitNumber
                  label="Between chunks after that (seconds)"
                  value={settings.timeouts.between_tokens}
                  min={10}
                  max={1800}
                  onCommit={(v) => save({ timeouts: { ...settings.timeouts, between_tokens: v } })}
                />
              </label>
            </div>
          </div>
        </>
      )}
      {err && <p className="text-sm text-danger">{err}</p>}
    </section>
  );
}

const PALETTES: [Palette, string][] = [
  ["claude", "Claude"],
  ["ayu", "Ayu"],
];
const THEMES: [Theme, string][] = [
  ["dark", "Dark"],
  ["light", "Light"],
  ["system", "System"],
];
const FONTS: [ReplyFont, string][] = [
  ["serif", "Serif"],
  ["sans", "Sans"],
];
const SIDE_CORNERS: [SideCorner, string][] = [
  ["top-left", "Top left"],
  ["top-right", "Top right"],
];

function Segmented<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: [T, string][];
  value: T;
  onChange: (v: T) => void;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className="flex rounded-lg border border-border p-0.5"
    >
      {options.map(([v, text]) => (
        <button
          key={v}
          type="button"
          role="radio"
          aria-checked={value === v}
          onClick={() => onChange(v)}
          className="h-7 rounded-md px-3 text-[13px] whitespace-nowrap text-text-muted hover:text-text aria-checked:bg-surface-2 aria-checked:text-text"
        >
          {text}
        </button>
      ))}
    </div>
  );
}

function AppearanceRows() {
  const { palette, theme, replyFont, replySize, chatWidth, sideCorner, set } = useAppearance();
  return (
    <>
      <SettingRow title="Theme" sub="The app's colors, and those of code in replies.">
        <Segmented
          label="Theme"
          options={PALETTES}
          value={palette}
          onChange={(p) => set({ palette: p })}
        />
      </SettingRow>
      <SettingRow title="Mode" sub="Dark by default; System follows your OS.">
        <Segmented
          label="Mode"
          options={THEMES}
          value={theme}
          onChange={(t) => set({ theme: t })}
        />
      </SettingRow>
      <SettingRow
        title="Reply font"
        sub="Replies in a serif (as on claude.ai) or the interface sans."
      >
        <Segmented
          label="Reply font"
          options={FONTS}
          value={replyFont}
          onChange={(f) => set({ replyFont: f })}
        />
      </SettingRow>
      <div className="rounded-xl border border-border bg-card px-4 py-3.5">
        <div className="flex items-center justify-between gap-4">
          <div>
            <div className="text-[14px]">Reply text size</div>
            <div className="mt-0.5 text-[12.5px] text-text-faint">{replySize}px</div>
          </div>
          <div className="flex items-center gap-3">
            <input
              type="range"
              aria-label="Reply text size"
              min={REPLY_SIZES.min}
              max={REPLY_SIZES.max}
              step={0.5}
              value={replySize}
              onChange={(e) => set({ replySize: Number(e.target.value) })}
              className="w-[180px] accent-[var(--color-accent)]"
            />
            {replySize !== REPLY_SIZES.default && (
              <button
                type="button"
                className="text-[12.5px] text-link hover:underline"
                onClick={() => set({ replySize: REPLY_SIZES.default })}
              >
                Reset
              </button>
            )}
          </div>
        </div>
        <p
          className="reply mt-3 border-t border-surface-2 pt-3 text-text-soft"
          style={{ lineHeight: 1.6 }}
        >
          The quick brown fox jumps over the lazy dog. Replies look like this.
        </p>
      </div>
      <SettingRow
        title="Chat width"
        sub={`Messages and the message box: ${chatWidth}px, or less if the window is narrower.`}
      >
        <div className="flex items-center gap-3">
          <input
            type="range"
            aria-label="Chat width"
            min={CHAT_WIDTHS.min}
            max={CHAT_WIDTHS.max}
            step={20}
            value={chatWidth}
            onChange={(e) => set({ chatWidth: Number(e.target.value) })}
            className="w-[180px] accent-[var(--color-accent)]"
          />
          {chatWidth !== CHAT_WIDTHS.default && (
            <button
              type="button"
              className="text-[12.5px] text-link hover:underline"
              onClick={() => set({ chatWidth: CHAT_WIDTHS.default })}
            >
              Reset
            </button>
          )}
        </div>
      </SettingRow>
      <SettingRow
        title="Side chat position"
        sub="Where side chats and side questions open. You can still move them."
      >
        <Segmented
          label="Side chat position"
          options={SIDE_CORNERS}
          value={sideCorner}
          onChange={(c) => set({ sideCorner: c })}
        />
      </SettingRow>
    </>
  );
}

function BackupRows() {
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<null | "export" | "import">(null);
  const [err, setErr] = useState<string | null>(null);
  const [report, setReport] = useState<ImportReport | null>(null);

  const doExport = async () => {
    setBusy("export");
    setErr(null);
    try {
      const name = `yudus-chat-backup-${new Date().toISOString().slice(0, 10)}.json`;
      await saveUrl(name, "/api/export", exportBackup);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const doImport = async (file: File) => {
    setBusy("import");
    setErr(null);
    setReport(null);
    try {
      let data: unknown;
      try {
        data = JSON.parse(await file.text());
      } catch {
        throw new Error("That file isn't JSON");
      }
      const r = await importBackup(data);
      setReport(r);
      await Promise.all([
        qc.invalidateQueries({ queryKey: chatsKey }),
        qc.invalidateQueries({ queryKey: modelsKey }),
        qc.invalidateQueries({ queryKey: ["settings"] }),
        qc.invalidateQueries({ queryKey: ["mcp-servers"] }),
        qc.invalidateQueries({ queryKey: ["tools"] }),
      ]);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const summary = (r: ImportReport) => {
    const parts = [`${r.chats} chat${r.chats === 1 ? "" : "s"} added`];
    if (r.chats_skipped) parts.push(`${r.chats_skipped} already here`);
    if (r.endpoints) parts.push(`${r.endpoints} endpoint${r.endpoints === 1 ? "" : "s"}`);
    if (r.model_overrides)
      parts.push(`${r.model_overrides} model setting${r.model_overrides === 1 ? "" : "s"}`);
    if (r.mcp_servers) parts.push(`${r.mcp_servers} MCP server${r.mcp_servers === 1 ? "" : "s"}`);
    if (r.settings) parts.push("settings restored");
    return parts.join(" · ");
  };

  return (
    <div className="rounded-xl border border-border bg-card px-4 py-3.5">
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          <div className="text-[14px]">Backup</div>
          <div className="mt-0.5 text-[12.5px] text-text-faint">
            One JSON file with every saved chat (and its files), endpoints, model settings, MCP
            servers and settings. API keys and MCP secrets are left out. Importing only adds what
            isn't here yet.
          </div>
        </div>
        <div className="flex shrink-0 gap-2">
          <button
            type="button"
            className={btn}
            disabled={busy !== null}
            onClick={() => void doExport()}
          >
            {busy === "export" ? "Exporting…" : "Export"}
          </button>
          <button
            type="button"
            className={btn}
            disabled={busy !== null}
            onClick={() => fileRef.current?.click()}
          >
            {busy === "import" ? "Importing…" : "Import…"}
          </button>
          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              if (f) void doImport(f);
            }}
          />
        </div>
      </div>
      {report && (
        <div className="mt-3 text-[13px] text-text-soft" role="status">
          Imported: {summary(report)}.
          {report.errors.length > 0 && (
            <ul className="mt-1 list-disc pl-5 text-[12.5px] text-danger">
              {report.errors.map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {err && <p className="mt-3 text-[13px] text-danger">{err}</p>}
    </div>
  );
}

function NotifyRow() {
  const { enabled, set } = useNotify();
  const [problem, setProblem] = useState<string | null>(null);
  return (
    <SettingRow
      title="Notify when a reply is ready"
      sub={
        problem ??
        "A system notification when a reply finishes, or a tool waits for you, while another window is in front."
      }
    >
      <Toggle
        label="Notify when a reply is ready"
        on={enabled}
        onChange={(v) => {
          setProblem(null);
          if (v) void enableNotifications().then(setProblem);
          else set(false);
        }}
      />
    </SettingRow>
  );
}

function DataSection() {
  const { data: settings } = useSettings();
  const [deleting, setDeleting] = useState(false);
  return (
    <section className="flex flex-col gap-4">
      <SectionHeading
        title="Appearance & data"
        sub="Appearance is kept in this browser. Chats are stored on this computer only."
      />
      <AppearanceRows />
      {/* The desktop window flashes its taskbar button instead: it gets no permission. */}
      {!isDesktop() && <NotifyRow />}
      <SettingRow
        title="Keyboard shortcuts"
        sub={`New chat, search, sidebar, copy the last reply… (${MOD}+/ shows them anywhere).`}
      >
        <button
          type="button"
          className={btn}
          onClick={() => useUi.getState().setShortcutsOpen(true)}
        >
          Show
        </button>
      </SettingRow>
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
      <BackupRows />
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
