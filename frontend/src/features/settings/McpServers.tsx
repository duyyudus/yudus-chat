import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { PlugIcon, RefreshIcon, TrashIcon } from "@/components/icons";
import {
  createMcpServer,
  deleteMcpServer,
  importMcpServers,
  listMcpServers,
  restartMcpServer,
  updateMcpServer,
  type McpServer,
  type McpServerInput,
  type Settings,
  type ToolPolicy,
} from "@/lib/api";
import { toolsKey } from "@/features/chat/actions";
import { btn, field, input, Toggle } from "./controls";

const mcpKey = ["mcp-servers"] as const;

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

function useServers(enabled: boolean) {
  return useQuery({
    queryKey: mcpKey,
    queryFn: listMcpServers,
    // Poll while a server is still connecting.
    refetchInterval: (q) =>
      enabled && q.state.data?.some((s) => s.status === "connecting") ? 1500 : false,
  });
}

/** The MCP servers card in Settings › Tools. */
export function McpSection({
  settings,
  save,
}: {
  settings: Settings;
  save: (patch: Partial<Settings>) => Promise<void>;
}) {
  const qc = useQueryClient();
  const on = settings.mcp_enabled;
  const { data: servers, error } = useServers(on);
  const [adding, setAdding] = useState<"form" | "json" | null>(null);

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: mcpKey });
    void qc.invalidateQueries({ queryKey: toolsKey });
  };

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-border bg-card px-4 py-3.5">
      <div className="flex items-start gap-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-[9px] bg-surface">
          <PlugIcon size={17} className="text-accent" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 text-[14.5px] font-semibold">
            MCP servers
            <span className="rounded-md border border-border px-1.5 py-0.5 text-[11.5px] font-medium text-text-muted">
              asks first
            </span>
          </div>
          <div className="mt-0.5 text-[13px] leading-normal text-text-muted">
            Add tools from stdio or HTTP MCP servers. Paste an mcpServers JSON config or add one by
            one. Each tool asks before it runs unless you set it to Auto.
          </div>
        </div>
        <Toggle
          label="Enable MCP servers"
          on={on}
          onChange={(v) => void save({ mcp_enabled: v }).then(refresh)}
        />
      </div>
      {error && <p className="text-[13px] text-danger">{error.message}</p>}
      {(servers ?? []).map((s) => (
        <ServerCard key={s.id} server={s} globalOn={on} onChange={refresh} />
      ))}
      {adding === "form" && (
        <ServerForm
          onCancel={() => setAdding(null)}
          onSaved={() => {
            setAdding(null);
            refresh();
          }}
        />
      )}
      {adding === "json" && (
        <ImportForm
          onCancel={() => setAdding(null)}
          onDone={() => {
            setAdding(null);
            refresh();
          }}
        />
      )}
      {adding === null && (
        <div className="flex gap-2">
          <button type="button" onClick={() => setAdding("form")} className={btn}>
            Add server
          </button>
          <button type="button" onClick={() => setAdding("json")} className={btn}>
            Paste JSON config
          </button>
        </div>
      )}
      {!on && (servers ?? []).length > 0 && (
        <p className="text-[12.5px] text-text-faint">
          MCP servers are off: none of them is connected.
        </p>
      )}
    </div>
  );
}

const STATUS: Record<McpServer["status"], [string, string]> = {
  connected: ["bg-[#7BBF7B]", "Connected"],
  connecting: ["bg-[#D9B657]", "Connecting…"],
  error: ["bg-danger", "Failed"],
  stopped: ["bg-text-faint", "Not connected"],
  disabled: ["bg-text-faint", "Off"],
};

function ServerCard({
  server: s,
  globalOn,
  onChange,
}: {
  server: McpServer;
  globalOn: boolean;
  onChange: () => void;
}) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [dot, label] = STATUS[s.status];
  const where = s.transport === "http" ? s.url : [s.command, ...s.args].join(" ");

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setErr(null);
    try {
      const res = await fn();
      if (res && typeof res === "object" && "id" in res) {
        qc.setQueryData<McpServer[]>(mcpKey, (list) =>
          list?.map((x) => (x.id === s.id ? (res as McpServer) : x)),
        );
      }
      onChange();
    } catch (e) {
      setErr(message(e));
    } finally {
      setBusy(false);
    }
  };

  const setPolicy = (tools: string[], policy: ToolPolicy) =>
    void run(() =>
      updateMcpServer(s.id, {
        tool_policy: Object.fromEntries(tools.map((t) => [t, policy])),
      }),
    );
  // The policy all tools share, or null when they differ.
  const shared = s.tools.every((t) => t.policy === s.tools[0].policy)
    ? (s.tools[0]?.policy ?? null)
    : null;

  if (editing) {
    return (
      <ServerForm
        server={s}
        onCancel={() => setEditing(false)}
        onSaved={() => {
          setEditing(false);
          onChange();
        }}
      />
    );
  }

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-surface-2 bg-bg/40 px-3 py-2.5">
      <div className="flex items-center gap-2">
        <span className="text-[14px] font-medium">{s.name}</span>
        <span className="rounded border border-border px-1 text-[11px] text-text-faint">
          {s.transport === "http" ? "HTTP" : "stdio"}
        </span>
        <span className="flex items-center gap-1.5 text-[12px] text-text-muted">
          <span aria-hidden="true" className={`size-2 rounded-full ${dot}`} />
          {label}
          {s.status === "connected" && ` · ${s.tools.length} tools`}
        </span>
        <span className="ml-auto flex items-center gap-1">
          <button
            type="button"
            data-tip="Reconnect and list its tools again"
            aria-label={`Restart ${s.name}`}
            disabled={busy || !s.enabled || !globalOn}
            onClick={() => void run(() => restartMcpServer(s.id))}
            className="flex size-7 items-center justify-center rounded-md text-text-muted hover:bg-surface-2 disabled:opacity-40"
          >
            <RefreshIcon size={14} className={busy ? "animate-spin" : ""} />
          </button>
          <button type="button" onClick={() => setEditing(true)} className={`${btn} h-7`}>
            Edit
          </button>
          <button
            type="button"
            data-tip="Remove server"
            aria-label={`Remove ${s.name}`}
            onClick={() => void run(() => deleteMcpServer(s.id))}
            className="flex size-7 items-center justify-center rounded-md text-text-muted hover:bg-surface-2 hover:text-danger"
          >
            <TrashIcon size={14} />
          </button>
          <Toggle
            label={`Enable ${s.name}`}
            on={s.enabled}
            onChange={(v) => void run(() => updateMcpServer(s.id, { enabled: v }))}
          />
        </span>
      </div>
      <div className="truncate font-mono text-[12px] text-text-faint" data-tip={where ?? ""}>
        {where}
      </div>
      {s.error && (
        <pre className="max-h-32 overflow-auto rounded-md bg-danger/10 p-2 font-mono text-[11.5px] whitespace-pre-wrap text-text-soft">
          {s.error}
        </pre>
      )}
      {err && <p className="text-[12.5px] text-danger">{err}</p>}
      {s.tools.length > 0 && (
        <ul className="flex flex-col">
          {s.tools.length > 1 && (
            <li className="flex items-center gap-3 py-1.5">
              <div className="min-w-0 flex-1 text-[12.5px] font-medium text-text-muted">
                All tools
              </div>
              <PolicySelect
                label={`Policy for all ${s.name} tools`}
                value={shared}
                onChange={(p) =>
                  setPolicy(
                    s.tools.map((t) => t.name),
                    p,
                  )
                }
              />
            </li>
          )}
          {s.tools.map((t) => (
            <li
              key={t.name}
              className="flex items-center gap-3 border-t border-surface-2 py-1.5 first:border-t-0"
            >
              <div className="min-w-0 flex-1">
                <div className="font-mono text-[12.5px] text-text">{t.name}</div>
                {t.description && (
                  <div
                    className="line-clamp-1 text-[12px] text-text-faint"
                    data-tip={t.description}
                  >
                    {t.description}
                  </div>
                )}
              </div>
              <PolicySelect
                label={`Policy for ${t.name}`}
                value={t.policy}
                onChange={(p) => setPolicy([t.name], p)}
              />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Ask first, Auto or Off. A null value shows as "Mixed", for tools that differ. */
function PolicySelect({
  label,
  value,
  onChange,
}: {
  label: string;
  value: ToolPolicy | null;
  onChange: (policy: ToolPolicy) => void;
}) {
  return (
    <select
      aria-label={label}
      value={value ?? "mixed"}
      onChange={(e) => onChange(e.target.value as ToolPolicy)}
      className="h-7 w-[88px] shrink-0 rounded-md border border-border bg-bg px-1.5 text-[12.5px] text-text"
    >
      {value === null && (
        <option value="mixed" disabled hidden>
          Mixed
        </option>
      )}
      <option value="ask">Ask first</option>
      <option value="auto">Auto</option>
      <option value="off">Off</option>
    </select>
  );
}

// `KEY=value` lines (env) or `Key: value` lines (headers).
function parsePairs(text: string, sep: "=" | ":"): Record<string, string> {
  const out: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const i = line.indexOf(sep);
    if (i <= 0) continue;
    out[line.slice(0, i).trim()] = line.slice(i + 1).trim();
  }
  return out;
}

const showPairs = (pairs: Record<string, string>, sep: "=" | ":") =>
  Object.entries(pairs)
    .map(([k, v]) => `${k}${sep === ":" ? ": " : "="}${v}`)
    .join("\n");

const area =
  "min-h-[64px] w-full resize-y rounded-lg border border-border bg-bg px-3 py-2 font-mono text-[12.5px] text-text outline-none placeholder:font-sans placeholder:text-text-faint focus:border-text-faint";

function ServerForm({
  server,
  onCancel,
  onSaved,
}: {
  server?: McpServer;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const [name, setName] = useState(server?.name ?? "");
  const [transport, setTransport] = useState<"stdio" | "http">(server?.transport ?? "stdio");
  const [command, setCommand] = useState(server?.command ?? "");
  const [args, setArgs] = useState((server?.args ?? []).join("\n"));
  const [env, setEnv] = useState(showPairs(server?.env ?? {}, "="));
  const [url, setUrl] = useState(server?.url ?? "");
  const [headers, setHeaders] = useState(showPairs(server?.headers ?? {}, ":"));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setErr(null);
    const body: McpServerInput =
      transport === "stdio"
        ? {
            name,
            transport,
            command: command.trim(),
            args: args
              .split("\n")
              .map((a) => a.trim())
              .filter(Boolean),
            env: parsePairs(env, "="),
          }
        : { name, transport, url: url.trim(), headers: parsePairs(headers, ":") };
    try {
      if (server) await updateMcpServer(server.id, body);
      else await createMcpServer(body);
      onSaved();
    } catch (e) {
      setErr(message(e));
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
      className="flex flex-col gap-3 rounded-lg border border-border bg-bg/40 p-3"
    >
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_auto]">
        <label className={field}>
          Name (prefixes its tools: name__tool)
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="filesystem"
            required
            className={input}
          />
        </label>
        <fieldset className={field}>
          <legend className="mb-1.5">Transport</legend>
          <div className="flex h-[38px] overflow-hidden rounded-lg border border-border">
            {(["stdio", "http"] as const).map((t) => (
              <button
                key={t}
                type="button"
                aria-pressed={transport === t}
                onClick={() => setTransport(t)}
                className={`px-3 text-[13px] ${transport === t ? "bg-surface-2 text-text" : "text-text-muted hover:bg-surface"}`}
              >
                {t === "stdio" ? "Local (stdio)" : "Remote (HTTP)"}
              </button>
            ))}
          </div>
        </fieldset>
      </div>
      {transport === "stdio" ? (
        <>
          <label className={field}>
            Command
            <input
              value={command}
              onChange={(e) => setCommand(e.target.value)}
              placeholder="npx"
              className={input}
            />
          </label>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className={field}>
              Arguments (one per line)
              <textarea
                value={args}
                onChange={(e) => setArgs(e.target.value)}
                placeholder={
                  "-y\n@modelcontextprotocol/server-filesystem\nC:\\Users\\me\\Documents"
                }
                className={area}
              />
            </label>
            <label className={field}>
              Environment (KEY=value per line)
              <textarea
                value={env}
                onChange={(e) => setEnv(e.target.value)}
                placeholder="API_TOKEN=…"
                className={area}
              />
            </label>
          </div>
        </>
      ) : (
        <>
          <label className={field}>
            URL (Streamable HTTP)
            <input
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://example.com/mcp"
              className={input}
            />
          </label>
          <label className={field}>
            Headers (Key: value per line)
            <textarea
              value={headers}
              onChange={(e) => setHeaders(e.target.value)}
              placeholder="Authorization: Bearer …"
              className={area}
            />
          </label>
        </>
      )}
      {server && (
        <p className="text-[12px] text-text-faint">
          Saved secrets show as ********; leave them as they are to keep them.
        </p>
      )}
      {err && <p className="text-[12.5px] text-danger">{err}</p>}
      <div className="flex justify-end gap-2">
        <button type="button" onClick={onCancel} className={btn}>
          Cancel
        </button>
        <button
          type="submit"
          disabled={busy || !name.trim()}
          className="h-8 rounded-lg bg-accent px-3 text-[13px] text-white hover:brightness-110 disabled:opacity-50"
        >
          {busy ? "Saving…" : server ? "Save" : "Add server"}
        </button>
      </div>
    </form>
  );
}

const EXAMPLE = `{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\\\Users\\\\me\\\\Documents"]
    }
  }
}`;

function ImportForm({ onCancel, onDone }: { onCancel: () => void; onDone: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    setErr(null);
    let config: unknown;
    try {
      config = JSON.parse(text);
    } catch {
      setErr("That isn't valid JSON.");
      return;
    }
    setBusy(true);
    try {
      const res = await importMcpServers(config);
      const notes = [
        ...res.errors,
        ...(res.skipped.length ? [`Already added: ${res.skipped.join(", ")}`] : []),
      ];
      if (res.added.length === 0) setErr(notes.join("\n") || "No servers were added.");
      else if (notes.length) {
        setErr(notes.join("\n"));
        setText("");
      } else onDone();
    } catch (e) {
      setErr(message(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border bg-bg/40 p-3">
      <label className={field}>
        Paste a config in the common mcpServers shape
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={EXAMPLE}
          spellCheck={false}
          className={`${area} min-h-[150px]`}
        />
      </label>
      {err && <p className="text-[12.5px] whitespace-pre-line text-danger">{err}</p>}
      <div className="flex justify-end gap-2">
        <button type="button" onClick={onCancel} className={btn}>
          Cancel
        </button>
        <button
          type="button"
          onClick={() => void submit()}
          disabled={busy || !text.trim()}
          className="h-8 rounded-lg bg-accent px-3 text-[13px] text-white hover:brightness-110 disabled:opacity-50"
        >
          {busy ? "Adding…" : "Add servers"}
        </button>
      </div>
    </div>
  );
}
