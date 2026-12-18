import { useState } from "react";
import { ChevronDownIcon, GlobeIcon, PageIcon, WrenchIcon } from "@/components/icons";
import type { ToolCall } from "./store";

export interface SearchResult {
  n: number;
  title: string;
  url: string;
  snippet: string;
}

const card = "overflow-hidden rounded-xl border border-surface-2 bg-card text-[13.5px]";
const row = "flex w-full items-center gap-2.5 px-3.5 py-2.5 text-left";

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

function seconds(ms: number | undefined): string {
  if (ms == null) return "";
  return `${(ms / 1000).toFixed(1)}s`;
}

function arg(call: ToolCall, key: string): string {
  const a = call.arguments;
  if (a && typeof a === "object" && key in a) {
    const v = (a as Record<string, unknown>)[key];
    return typeof v === "string" ? v : JSON.stringify(v);
  }
  return "";
}

function Spinner() {
  return (
    <span
      aria-hidden="true"
      className="size-3.5 shrink-0 animate-spin rounded-full border-2 border-text-faint border-t-transparent"
    />
  );
}

/** The right-hand status text: spinner while running, else the summary and timing. */
function Status({ call, extra }: { call: ToolCall; extra?: string }) {
  if (call.status === "running") {
    return (
      <span className="ml-auto flex items-center gap-2 text-xs text-text-faint">
        <Spinner />
        Running…
      </span>
    );
  }
  if (call.status === "cancelled") {
    return <span className="ml-auto text-xs text-text-faint">Cancelled</span>;
  }
  const parts = [extra ?? call.summary, call.cached ? "reused" : seconds(call.durationMs)].filter(
    Boolean,
  );
  return (
    <span
      className={`ml-auto shrink-0 pl-2 text-xs ${call.ok === false ? "text-danger" : "text-text-faint"}`}
    >
      {parts.join(" · ")}
    </span>
  );
}

export function WebSearchCard({ call }: { call: ToolCall }) {
  const results = (call.meta?.results as SearchResult[] | undefined) ?? [];
  const [open, setOpen] = useState(false);
  const query = (call.meta?.query as string | undefined) ?? arg(call, "query");
  const canOpen = results.length > 0;
  const title = call.status === "running" ? "Searching the web" : "Searched the web";
  return (
    <div className={card}>
      <button
        type="button"
        onClick={() => canOpen && setOpen(!open)}
        aria-expanded={canOpen ? open : undefined}
        disabled={!canOpen}
        className={`${row} ${canOpen ? "hover:bg-surface/40" : "cursor-default"}`}
      >
        <GlobeIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">{title}</span>
        {query && <span className="min-w-0 truncate text-text-muted">“{query}”</span>}
        <Status call={call} extra={canOpen ? `${results.length} results` : undefined} />
        {canOpen && (
          <ChevronDownIcon
            size={12}
            strokeWidth={2.4}
            className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
          />
        )}
      </button>
      {open && (
        <ol className="flex flex-col gap-0.5 px-2 pb-2">
          {results.map((r) => (
            <li key={r.n}>
              <a
                href={r.url}
                target="_blank"
                rel="noopener noreferrer"
                title={r.snippet || r.title}
                className="flex items-center gap-2.5 rounded-lg px-2 py-1.5 text-[13px] text-text no-underline hover:bg-surface"
              >
                <span className="flex size-5 shrink-0 items-center justify-center rounded-[5px] bg-surface-2 text-[11px] text-text-soft">
                  {r.n}
                </span>
                <span className="min-w-0 flex-1 truncate">{r.title}</span>
                <span className="shrink-0 text-xs text-text-faint">{hostOf(r.url)}</span>
              </a>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export function FetchPageCard({ call }: { call: ToolCall }) {
  const url = (call.meta?.url as string | undefined) ?? arg(call, "url");
  const page = call.meta?.page as number | undefined;
  const pages = call.meta?.pages as number | undefined;
  const label = url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "");
  const extra =
    call.ok === false ? call.summary : pages && pages > 1 ? `page ${page} of ${pages}` : undefined;
  const isHttp = /^https?:\/\//i.test(url);
  return (
    <div className={`${card} ${row}`}>
      <PageIcon size={16} className="shrink-0 text-accent" />
      <span className="shrink-0">{call.status === "running" ? "Reading page" : "Read page"}</span>
      {isHttp ? (
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          title={(call.meta?.title as string | undefined) || url}
          className="min-w-0 truncate font-mono text-[12.5px]"
        >
          {label}
        </a>
      ) : (
        <span className="min-w-0 truncate font-mono text-[12.5px] text-text-muted">{label}</span>
      )}
      <Status call={call} extra={extra} />
    </div>
  );
}

export function GenericToolCard({ call }: { call: ToolCall }) {
  const [open, setOpen] = useState(false);
  const args =
    typeof call.arguments === "string" ? call.arguments : JSON.stringify(call.arguments, null, 2);
  return (
    <div className={card}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={`${row} hover:bg-surface/40`}
      >
        <WrenchIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0 font-mono text-[12.5px]">{call.name}</span>
        <Status call={call} />
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <pre className="mx-3 mb-3 max-h-60 overflow-auto rounded-lg bg-sidebar p-3 font-mono text-[12px] leading-relaxed whitespace-pre-wrap text-text-soft">
          {args}
        </pre>
      )}
    </div>
  );
}

export function ToolCard({ call }: { call: ToolCall }) {
  if (call.name === "web_search") return <WebSearchCard call={call} />;
  if (call.name === "fetch_page") return <FetchPageCard call={call} />;
  return <GenericToolCard call={call} />;
}
