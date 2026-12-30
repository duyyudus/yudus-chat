import { useEffect, useState } from "react";
import {
  CalculatorIcon,
  ChevronDownIcon,
  DownloadIcon,
  CodeIcon,
  EyeIcon,
  FolderIcon,
  GlobeIcon,
  PageIcon,
  PencilIcon,
  PlugIcon,
  SearchIcon,
  WrenchIcon,
  WidgetIcon,
  TerminalIcon,
  BookIcon,
} from "@/components/icons";
import { Markdown } from "@/components/Markdown";
import { elapsed, seconds } from "@/lib/duration";
import type { Answer } from "./permissions";
import { isPending, useChat, useChatStore, useThisChat, type ToolCall } from "./store";
import { useFileLink, usePreview } from "@/features/preview/store";
import { FILE_WRITERS } from "./derive";
import { QuestionCard } from "./QuestionCard";
import { TaskCard } from "./TaskCard";
import { arg, card, row, smallLabel } from "./toolCard";
import { MadeFiles } from "./MadeFiles";
import type { CallPictures } from "./pictures";
import { ToolImages, type ToolImage } from "./ToolImages";

export interface SearchResult {
  n: number;
  title: string;
  url: string;
  snippet: string;
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

/** "Running…" with the time since `startedAt`, from the first second on. */
function Running({ startedAt }: { startedAt?: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const ms = startedAt === undefined ? 0 : now - startedAt;
  return (
    <span className="ml-auto flex shrink-0 items-center gap-2 pl-2 text-xs text-text-faint tabular-nums">
      <Spinner />
      Running…{ms >= 1000 && ` ${elapsed(ms)}`}
    </span>
  );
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
export function Status({ call, extra }: { call: ToolCall; extra?: string }) {
  if (call.status === "needs_approval") {
    return <span className="ml-auto shrink-0 pl-2 text-xs text-accent-soft">Waiting for you</span>;
  }
  if (call.status === "skipped") {
    return <span className="ml-auto shrink-0 pl-2 text-xs text-text-faint">Skipped</span>;
  }
  if (call.status === "queued") {
    return <span className="ml-auto shrink-0 pl-2 text-xs text-text-faint">Waiting its turn</span>;
  }
  if (call.status === "running") {
    return <Running startedAt={call.startedAt} />;
  }
  if (call.status === "unknown") {
    return (
      <span
        title={`${call.summary ?? "Interrupted"}. It may have done part of its work, or all of it.`}
        className="ml-auto shrink-0 pl-2 text-xs text-danger"
      >
        Cut off: may have run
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
  const problems = (call.meta?.problems as string[] | undefined) ?? [];
  const canOpen = results.length > 0;
  const title = isPending(call) ? "Searching the web" : "Searched the web";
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
      {problems.length > 0 && (
        <p className="px-3.5 pb-2.5 text-[12.5px] text-danger">{problems.join(" · ")}</p>
      )}
      {open && (
        <ol className="flex flex-col gap-0.5 px-2 pb-2">
          {results.map((r) => (
            <li key={r.n}>
              <a
                href={r.url}
                target="_blank"
                rel="noopener noreferrer"
                data-tip={r.snippet || r.title}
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
      <span className="shrink-0">{isPending(call) ? "Reading page" : "Read page"}</span>
      {isHttp ? (
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          data-tip={(call.meta?.title as string | undefined) || url}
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

// browser_save shows as a file card.
const BROWSER_TOOLS = ["browser_open", "browser_read", "browser_act"];

/** The browser tools: what the model did on which page, and the steps it wants to take. */
export function BrowserCard({ call }: { call: ToolCall }) {
  const chat = useThisChat((s) => s.chat);
  const { browser, showBrowser } = usePreview();
  // The browser is the main chat's: a side chat is refused it, so there is nothing to show.
  const refused = useChatStore() !== useChat;
  const chatId = refused ? null : (chat?.id ?? null);

  const waiting = call.status === "needs_approval";
  const m = call.meta ?? {};
  const url = (m.url as string | undefined) || arg(call, "url");
  const steps = (m.steps as string[] | undefined) ?? [];
  const question = m.question as string | undefined;
  const failed = m.failed as string | undefined;
  const [opened, setOpen] = useState<boolean | null>(null);
  const more = steps.length > 0 || !!failed;
  const open = more && (opened ?? waiting);
  const label = url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "");
  const running = isPending(call);
  const wantsLocal = waiting && !!m.local;
  const find = m.find as string | undefined;
  const title = refused
    ? "Browser"
    : call.name === "browser_open"
      ? wantsLocal
        ? "Wants to open"
        : running
          ? "Opening"
          : "Opened"
      : call.name === "browser_read"
        ? m.picture
          ? "Looked at"
          : find
            ? `Searched for “${find}” in`
            : running
              ? "Reading"
              : "Read"
        : waiting
          ? "Wants to use the page"
          : running
            ? "Using"
            : steps.length === 1
              ? steps[0]
              : "Used";
  return (
    <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
      <div className={row}>
        <GlobeIcon size={16} className="shrink-0 text-accent" />
        <span className="max-w-[60%] shrink-0 truncate" title={title}>
          {title}
        </span>
        {refused ? (
          <span className="min-w-0 truncate font-mono text-[12.5px] text-text-muted">{label}</span>
        ) : (
          <button
            type="button"
            onClick={() => chatId && showBrowser(chatId)}
            title={`Show the browser: ${(m.title as string | undefined) || url}`}
            className="min-w-0 truncate font-mono text-[12.5px] text-text-muted hover:text-text"
          >
            {label}
          </button>
        )}
        <Status
          call={call}
          extra={
            call.ok === false
              ? call.summary
              : failed
                ? "Stopped early"
                : steps.length > 1
                  ? `${steps.length} steps`
                  : ""
          }
        />
        {chatId && browser !== chatId && (
          <button
            type="button"
            aria-label="Show the browser"
            onClick={() => showBrowser(chatId)}
            className="flex h-7 shrink-0 items-center gap-1.5 rounded-lg px-2 text-[12.5px] text-text-soft hover:bg-surface-2 hover:text-text"
          >
            <EyeIcon size={14} />
            Show
          </button>
        )}
        {more && (
          <button
            type="button"
            aria-label="Show the steps"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
            className="shrink-0 text-text-muted"
          >
            <ChevronDownIcon size={12} strokeWidth={2.4} className={open ? "rotate-180" : ""} />
          </button>
        )}
      </div>
      {open && (
        <div className="px-3.5 pb-3 text-[13px] text-text-soft">
          {question && <p className="mb-2">The page asks: {question}</p>}
          <ol className="list-decimal space-y-1 pl-5">
            {steps.map((s, i) => (
              <li key={i} className="break-words">
                {s}
              </li>
            ))}
          </ol>
          {failed && <p className="mt-2 break-words text-text-muted">Stopped: {failed}</p>}
        </div>
      )}
      <ApprovalBar
        call={call}
        what=""
        question={
          m.local === "file"
            ? "Open this file, which isn't in the chat's folder?"
            : m.local === "server"
              ? "Open this address on your own computer?"
              : "Do this on the page?"
        }
        reason={m.local ? "" : undefined}
      />
    </div>
  );
}

const pre =
  "max-h-60 overflow-auto rounded-lg bg-sidebar p-3 font-mono text-[12px] leading-relaxed whitespace-pre-wrap text-text-soft";

/** In place of the buttons, from when the user answers until the reply goes on. */
export function AnswerSent({ answer }: { answer: Answer }) {
  return (
    <p
      role="status"
      className="border-t border-surface-2 px-3.5 py-2.5 text-[12.5px] text-text-muted"
    >
      {answer.state === "checking"
        ? "No answer from the app yet. Checking whether yours got there…"
        : "Sending your answer…"}
    </p>
  );
}

/** Run / Skip buttons for a call that waits for the user. */
export function ApprovalBar({
  call,
  what,
  question,
  reason = "It may hold passwords or keys, so this always asks.",
}: {
  call: ToolCall;
  what: string;
  /** Why "always allow" isn't offered. */
  reason?: string;
  /** Asked instead of "Run {what}?". */
  question?: string;
}) {
  const answer = useThisChat((s) => s.answerTool);
  const sent = useThisChat((s) => s.answers[call.approvalId ?? ""]);
  const again = call.meta?.asked_again === true;
  // The folder this reply works in, which may not be the one the chat has now.
  const links = useFileLink();
  const inFolder =
    call.name in FILE_TOOLS ||
    ["run_python", "run_command", "browser_save", "task"].includes(call.name);
  const where = inFolder ? links?.folder : undefined;
  // Asked again: a second click meant for the question before must not answer this one.
  const [ready, setReady] = useState<string | undefined>();
  const [checked, setChecked] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setReady(call.approvalId), 700);
    return () => clearTimeout(t);
  }, [call.approvalId]);
  if (call.status !== "needs_approval") return null;
  if (sent && sent.state !== "open") return <AnswerSent answer={sent} />;
  // Its question comes with the reply's events, right after the chat is loaded.
  const unknown = !call.approvalId;
  const tooSoon = again && ready !== call.approvalId;
  // A private file: "always allow" doesn't hold for it.
  const alwaysAsks = call.meta?.always_asks === true;
  // Earlier steps in the browser nobody knows the outcome of.
  const unsettled = Array.isArray(call.meta?.unsettled) ? (call.meta.unsettled as string[]) : [];
  const btn = "h-8 rounded-lg px-3 text-[13px] disabled:opacity-50";
  return (
    <div className="flex flex-wrap items-center gap-2 border-t border-surface-2 px-3.5 py-2.5">
      {again && (
        <p role="alert" className="w-full text-[12.5px] text-danger">
          This changed after you were asked, so nothing was done. Have another look.
        </p>
      )}
      {unsettled.length > 0 && (
        <div role="alert" className="w-full text-[12.5px] text-danger">
          It isn&apos;t known whether this was done before, so check the page:
          <ul className="list-disc pl-5">
            {unsettled.map((s) => (
              <li key={s} className="break-words">
                {s}
              </li>
            ))}
          </ul>
          <label className="mt-1 flex items-center gap-2 text-text-soft">
            <input
              type="checkbox"
              checked={checked}
              onChange={(e) => setChecked(e.target.checked)}
            />
            I&apos;ve checked. Don&apos;t warn about it again
          </label>
        </div>
      )}
      {call.meta?.uncertain === true && !unsettled.length && (
        <p role="alert" className="w-full text-[12.5px] text-danger">
          A call like this one was cut off before and may already have done its work. Running this
          could do it twice.
        </p>
      )}
      {sent?.error && (
        <p role="alert" className="w-full text-[12.5px] text-danger">
          {sent.error}
        </p>
      )}
      {where !== undefined && (
        <p className="w-full text-[12.5px] break-all text-text-muted">
          In {where || "the chat's own folder"}
          {links?.moved && (
            <span className="text-danger">. The chat works in another folder now.</span>
          )}
        </p>
      )}
      <span className="mr-auto text-[12.5px] text-text-muted">
        {question ?? `Run ${what}?`}
        {alwaysAsks && !call.meta?.uncertain && ` ${reason}`}
      </span>
      <button
        type="button"
        disabled={unknown}
        onClick={() => void answer(call.id, false)}
        className={`${btn} border border-border text-text-soft hover:bg-surface-2`}
      >
        Skip
      </button>
      {!alwaysAsks && (
        <button
          type="button"
          disabled={unknown || tooSoon}
          onClick={() => void answer(call.id, true, true)}
          data-tip="Run this tool without asking for the rest of this chat"
          className={`${btn} border border-border text-text-soft hover:bg-surface-2`}
        >
          Always allow in this chat
        </button>
      )}
      <button
        type="button"
        disabled={unknown || tooSoon}
        onClick={() => void answer(call.id, true, false, checked)}
        className={`${btn} bg-accent text-on-accent hover:brightness-110`}
      >
        Run
      </button>
    </div>
  );
}

/** Code in a fence longer than any backtick run inside it. */
function fenced(code: string, lang: string): string {
  const longest = Math.max(2, ...(code.match(/`+/g) ?? []).map((m) => m.length));
  const fence = "`".repeat(longest + 1);
  return `${fence}${lang}\n${code}\n${fence}`;
}

/** The PyPI packages to install before the code runs. */
function packagesOf(call: ToolCall): string {
  const a = call.arguments;
  const p = typeof a === "string" ? undefined : (a as Record<string, unknown> | null)?.packages;
  return Array.isArray(p) ? p.join(", ") : typeof p === "string" ? p : "";
}

export function PythonCard({ call, earlier }: { call: ToolCall; earlier?: ToolImage[] }) {
  const waiting = call.status === "needs_approval";
  const [opened, setOpen] = useState<boolean | null>(null);
  const open = opened ?? waiting;
  const code = arg(call, "code") || arg(call, "python");
  const packages = packagesOf(call);
  const m = call.meta ?? {};
  const stdout = (m.stdout as string | undefined) ?? "";
  const stderr = (m.stderr as string | undefined) ?? "";
  const result = m.result as string | null | undefined;
  const firstLine = code.split("\n").find((l) => l.trim()) ?? "";
  const title = waiting
    ? "Wants to run Python"
    : isPending(call)
      ? "Running Python"
      : call.status === "skipped"
        ? "Python (skipped)"
        : "Ran Python";
  return (
    <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={`${row} hover:bg-surface/40`}
      >
        <CodeIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">{title}</span>
        {!open && firstLine && (
          <span className="min-w-0 truncate font-mono text-[12px] text-text-muted">
            {firstLine}
          </span>
        )}
        <Status call={call} extra={call.ok === false ? call.summary : undefined} />
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <div className="flex flex-col gap-2.5 px-3.5 pb-3">
          {packages && (
            <div className="text-[12.5px] text-text-soft">
              Installs if missing: <span className="font-mono">{packages}</span>
            </div>
          )}
          <div className="tool-code">
            <Markdown>{fenced(code, "python")}</Markdown>
          </div>
          {stdout && (
            <div>
              <div className={smallLabel}>Output</div>
              <pre className={pre}>{stdout}</pre>
            </div>
          )}
          {stderr && (
            <div>
              <div className={smallLabel}>Errors</div>
              <pre className={`${pre} text-[#F0A3A3]`}>{stderr}</pre>
            </div>
          )}
          {result != null && (
            <div>
              <div className={smallLabel}>Result</div>
              <pre className={pre}>{result}</pre>
            </div>
          )}
          <EarlierImages images={earlier} />
        </div>
      )}
      <ApprovalBar
        call={call}
        what={packages ? "this code and install its packages" : "this code"}
      />
    </div>
  );
}

/** skill: which skill (or file of one) was loaded, and its text. */
export function SkillCard({ call }: { call: ToolCall }) {
  const [open, setOpen] = useState(false);
  const m = call.meta ?? {};
  const name = (m.name as string | undefined) ?? arg(call, "name");
  const file = (m.file as string | null | undefined) ?? (arg(call, "file") || null);
  const text = (m.text as string | undefined) ?? "";
  const inFolder = m.source === "folder";
  const title = isPending(call)
    ? "Loading a skill"
    : file
      ? "Read from the skill"
      : "Used the skill";
  return (
    <div className={card}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        disabled={!text}
        className={`${row} hover:bg-surface/40 disabled:cursor-default`}
      >
        <BookIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">{title}</span>
        <span className="min-w-0 truncate font-mono text-[12px] text-text-muted">
          {name}
          {file ? ` · ${file}` : ""}
        </span>
        {inFolder && <span className="shrink-0 text-[11.5px] text-text-faint">this folder</span>}
        <Status call={call} extra={call.ok === false ? call.summary : undefined} />
        {text && (
          <ChevronDownIcon
            size={12}
            strokeWidth={2.4}
            className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
          />
        )}
      </button>
      {open && text && (
        <div className="px-3.5 pb-3">
          <pre className={pre}>{text}</pre>
        </div>
      )}
    </div>
  );
}

/** run_command: the command, where it ran, and its output. */
export function CommandCard({ call }: { call: ToolCall }) {
  const waiting = call.status === "needs_approval";
  const [opened, setOpen] = useState<boolean | null>(null);
  const open = opened ?? waiting;
  const command = arg(call, "command") || arg(call, "cmd");
  const workdir = arg(call, "workdir") || arg(call, "cwd");
  const m = call.meta ?? {};
  const output = (m.output as string | undefined) ?? "";
  const shell = (m.shell as string | undefined) ?? "";
  // A read-only git command: run by itself, straight with git instead of in the shell.
  const unasked = m.unasked === true;
  const firstLine = command.split("\n").find((l) => l.trim()) ?? "";
  const title = waiting
    ? "Wants to run a command"
    : isPending(call)
      ? "Running a command"
      : call.status === "skipped"
        ? "Command (skipped)"
        : "Ran a command";
  return (
    <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={`${row} hover:bg-surface/40`}
      >
        <TerminalIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">{title}</span>
        {!open && firstLine && (
          <span className="min-w-0 truncate font-mono text-[12px] text-text-muted">
            {firstLine}
          </span>
        )}
        <Status call={call} extra={call.ok === false ? call.summary : undefined} />
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <div className="flex flex-col gap-2.5 px-3.5 pb-3">
          {(shell || (workdir && workdir !== ".")) && (
            <div className="text-[12.5px] text-text-soft">
              {unasked ? "Ran without asking: it only reads" : shell && <>In {shell}</>}
              {workdir && workdir !== "." && (
                <>
                  {shell ? ", in " : "In "}
                  <span className="font-mono">{workdir}</span>
                </>
              )}
            </div>
          )}
          <div className="tool-code">
            <Markdown>{fenced(command, /powershell/i.test(shell) ? "powershell" : "sh")}</Markdown>
          </div>
          {output && (
            <div>
              <div className={smallLabel}>Output</div>
              <pre className={pre}>{output}</pre>
            </div>
          )}
          {waiting && (
            <p className="text-[12.5px] text-text-muted">
              Undo can&apos;t take back what a command changes, only the file tools&apos; edits.
            </p>
          )}
        </div>
      )}
      <ApprovalBar call={call} what="this command" />
    </div>
  );
}

/** MCP tools and anything else: the arguments and the result. */
export function GenericToolCard({ call, earlier }: { call: ToolCall; earlier?: ToolImage[] }) {
  const waiting = call.status === "needs_approval";
  const [opened, setOpen] = useState<boolean | null>(null);
  const open = opened ?? waiting;
  const args =
    typeof call.arguments === "string" ? call.arguments : JSON.stringify(call.arguments, null, 2);
  const split = call.name.indexOf("__");
  const server = split > 0 ? call.name.slice(0, split) : null;
  const tool = split > 0 ? call.name.slice(split + 2) : call.name;
  const preview = call.meta?.preview as string | undefined;
  const Icon = server ? PlugIcon : WrenchIcon;
  return (
    <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={`${row} hover:bg-surface/40`}
      >
        <Icon size={16} className="shrink-0 text-accent" />
        {server && <span className="shrink-0 text-text-muted">{server}</span>}
        {server && <span className="shrink-0 text-text-faint">›</span>}
        <span className="min-w-0 truncate font-mono text-[12.5px]">{tool}</span>
        <Status call={call} />
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <div className="flex flex-col gap-2.5 px-3.5 pb-3">
          <div>
            <div className={smallLabel}>Arguments</div>
            <pre className={pre}>{args}</pre>
          </div>
          {preview && (
            <div>
              <div className={smallLabel}>Result</div>
              <pre className={pre}>{preview}</pre>
            </div>
          )}
          <EarlierImages images={earlier} />
        </div>
      )}
      <ApprovalBar call={call} what={server ? `${tool} from ${server}` : tool} />
    </div>
  );
}

const FILE_TOOLS: Record<
  string,
  { label: string; verb: string; kind: string; Icon: typeof WrenchIcon }
> = {
  list_files: { label: "Listed", verb: "list", kind: "listing", Icon: FolderIcon },
  read_file: { label: "Read", verb: "read", kind: "file read", Icon: PageIcon },
  search_files: { label: "Searched", verb: "search", kind: "file search", Icon: SearchIcon },
  write_file: { label: "Wrote", verb: "write", kind: "file write", Icon: PencilIcon },
  write_workbook: { label: "Wrote", verb: "write", kind: "file write", Icon: PencilIcon },
  edit_workbook: { label: "Edited", verb: "edit", kind: "file edit", Icon: PencilIcon },
  format_workbook: { label: "Formatted", verb: "format", kind: "file edit", Icon: PencilIcon },
  write_document: { label: "Wrote", verb: "write", kind: "file write", Icon: PencilIcon },
  edit_file: { label: "Edited", verb: "edit", kind: "file edit", Icon: PencilIcon },
  copy_file: { label: "Copied", verb: "copy", kind: "file copy", Icon: PageIcon },
  browser_save: { label: "Saved", verb: "save", kind: "download", Icon: DownloadIcon },
};

/** A unified diff: added lines green, removed red, hunk headers faint. */
export function DiffView({ diff }: { diff: string }) {
  return (
    <div className="max-h-96 overflow-auto rounded-lg bg-sidebar py-2 font-mono text-[12px] leading-relaxed">
      {diff.split("\n").map((line, i) => {
        const kind = line.startsWith("@@")
          ? "text-text-faint"
          : line.startsWith("+")
            ? "bg-online/12 text-text"
            : line.startsWith("-")
              ? "bg-danger/12 text-text"
              : line.startsWith("…")
                ? "text-text-faint italic"
                : "text-text-soft";
        return (
          <div key={i} className={`px-3 whitespace-pre-wrap ${kind}`}>
            {line || " "}
          </div>
        );
      })}
    </div>
  );
}

/** A file tool: what it worked on in the header; what it wrote, or what it found, inside. */
export function FileToolCard({ call }: { call: ToolCall }) {
  const waiting = call.status === "needs_approval";
  const diff = call.meta?.diff as string | undefined;
  const [opened, setOpen] = useState<boolean | null>(null);
  // A diff starts closed, also while waiting: the header's counts say how big it is.
  const open = opened ?? (waiting && diff === undefined);
  const { label, verb, Icon } = FILE_TOOLS[call.name]!;
  const links = useFileLink();
  const title = waiting
    ? `Wants to ${verb}`
    : call.status === "queued"
      ? `Going to ${verb}`
      : call.status === "error"
        ? `Couldn't ${verb}`
        : call.status === "skipped" || call.status === "cancelled"
          ? `Didn't ${verb}`
          : label;
  const saving = call.name === "browser_save";
  const copying = call.name === "copy_file";
  const saved = saving || copying ? ((call.meta?.path as string | undefined) ?? "") : "";
  const path = saved || arg(call, "path") || ".";
  const query = arg(call, "query");
  const glob = arg(call, "glob");
  const target =
    call.name === "search_files"
      ? [query && `“${query}”`, glob, path !== "." && `in ${path}`].filter(Boolean).join(" ")
      : saving && !saved
        ? ((call.meta?.what as string | undefined) ?? arg(call, "url"))
        : path;
  const preview = call.meta?.preview as string | undefined;
  const added = call.meta?.added as number | undefined;
  const removed = call.meta?.removed as number | undefined;
  // write_file over an image, a spreadsheet…: its diff can only show the new text.
  const binary = call.meta?.replaces_binary === true;
  let body: React.ReactNode = null;
  if (diff !== undefined) {
    body = (
      <>
        {binary && (
          <p className="text-[12.5px] text-danger">
            {path} is a binary file (an image, a document…), not text. This replaces all of it with
            the text below.
          </p>
        )}
        {call.meta?.replaces_workbook === true && (
          <p className="text-[12.5px] text-danger">
            {path} is there already. This replaces all of it: formatting, charts and sheets not
            given here are lost.
          </p>
        )}
        {call.meta?.replaces_document === true && (
          <p className="text-[12.5px] text-danger">
            {path} is there already. This replaces all of it: its own formatting, pictures and
            comments are lost.
          </p>
        )}
        {diff ? (
          <DiffView diff={diff} />
        ) : (
          <p className="text-[12.5px] text-text-faint">The file stays as it is.</p>
        )}
      </>
    );
  } else if (call.name === "write_file") {
    body = (
      <div>
        <div className={smallLabel}>Content</div>
        <pre className={pre}>{arg(call, "content")}</pre>
      </div>
    );
  } else if (call.name === "edit_file") {
    body = (
      <>
        <div>
          <div className={smallLabel}>
            Replace{arg(call, "replace_all") === "true" ? " every match of" : ""}
          </div>
          <pre className={pre}>{arg(call, "old_text")}</pre>
        </div>
        <div>
          <div className={smallLabel}>With</div>
          <pre className={pre}>{arg(call, "new_text")}</pre>
        </div>
      </>
    );
  } else if (preview) {
    body = <pre className={pre}>{preview}</pre>;
  } else if (copying && call.meta?.source) {
    body = (
      <p className="text-[12.5px] break-all text-text-soft">From {String(call.meta.source)}</p>
    );
  } else if (saving && (call.meta?.source || call.meta?.url)) {
    const from = String(call.meta.source || call.meta.url);
    body = (
      <p className="text-[12.5px] break-all text-text-soft">
        From {from}
        {waiting && ` to ${(call.meta.into as string) || "the working folder"}`}
      </p>
    );
  }
  const question = ["write_file", "write_workbook", "write_document"].includes(call.name)
    ? `Write ${path}?`
    : ["edit_file", "edit_workbook", "format_workbook"].includes(call.name)
      ? `Make this change to ${path}?`
      : saving
        ? "Save this file in the working folder?"
        : copying
          ? "Make this copy?"
          : undefined;
  // A file it read or wrote can be opened in the preview pane (saved chats).
  const canShow =
    !!links &&
    (call.name === "read_file" || FILE_WRITERS.includes(call.name)) &&
    call.status === "done" &&
    call.ok !== false &&
    path !== "." &&
    // A file attached to the chat isn't in its folder: its path is a full one.
    !/^([a-z]:)?\//i.test(path);
  return (
    <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
      <div className="flex items-center">
        <button
          type="button"
          onClick={() => body && setOpen(!open)}
          aria-expanded={body ? open : undefined}
          className={`${row} min-w-0 flex-1 ${body ? "hover:bg-surface/40" : "cursor-default"}`}
        >
          <Icon size={16} className="shrink-0 text-accent" />
          <span className="shrink-0">{title}</span>
          <span className="min-w-0 truncate font-mono text-[12.5px] text-text-muted">{target}</span>
          {binary ? (
            <span className="shrink-0 text-[12px] text-danger">replaces a binary file</span>
          ) : diff !== undefined && (added || removed) ? (
            <span className="shrink-0 font-mono text-[12px]">
              <span className="text-online">+{added}</span>{" "}
              <span className="text-danger">−{removed}</span>
            </span>
          ) : null}
          <Status call={call} />
          {body && (
            <ChevronDownIcon
              size={12}
              strokeWidth={2.4}
              className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
            />
          )}
        </button>
        {canShow && (
          <button
            type="button"
            aria-label={`Preview ${path}`}
            title={links.moved ?? "Preview"}
            disabled={!!links.moved}
            onClick={() => links.open(path)}
            className="mr-2 flex size-7 shrink-0 items-center justify-center rounded-md text-text-muted hover:bg-surface-2 hover:text-text disabled:pointer-events-auto disabled:opacity-40"
          >
            <EyeIcon size={15} />
          </button>
        )}
      </div>
      {open && body && <div className="flex flex-col gap-2.5 px-3.5 pb-3">{body}</div>}
      <ApprovalBar call={call} what={call.name} question={question} />
    </div>
  );
}

/** Formulas and their results: the first formula in the header, all of them inside. */
function CalculateCard({ call }: { call: ToolCall }) {
  const [open, setOpen] = useState(false);
  const results =
    (call.meta?.calculations as { formula: string; result: string | null }[] | undefined) ?? [];
  return (
    <div className={card}>
      <button
        type="button"
        onClick={() => results.length > 0 && setOpen(!open)}
        aria-expanded={results.length > 0 ? open : undefined}
        className={`${row} ${results.length > 0 ? "hover:bg-surface/40" : "cursor-default"}`}
      >
        <CalculatorIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">Calculated</span>
        <span className="min-w-0 truncate font-mono text-[12.5px] text-text-muted">
          {results[0]?.formula}
        </span>
        <Status call={call} />
        {results.length > 0 && (
          <ChevronDownIcon
            size={12}
            strokeWidth={2.4}
            className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
          />
        )}
      </button>
      {open && (
        <dl className="flex flex-col gap-1.5 px-3.5 pb-3 font-mono text-[12.5px]">
          {results.map((r, i) => (
            <div key={i} className="flex justify-between gap-4">
              <dt className="min-w-0 break-all text-text-muted">{r.formula}</dt>
              <dd className="shrink-0 max-w-[50%] break-words">{r.result ?? "no result"}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

/** widget: its code. The widget itself shows below the card (Widget.tsx). */
function WidgetCard({ call }: { call: ToolCall }) {
  const waiting = call.status === "needs_approval";
  const [opened, setOpen] = useState<boolean | null>(null);
  const open = opened ?? waiting;
  const html = arg(call, "html");
  const failed = call.ok === false && (call.status === "error" || call.status === "unknown");
  const title = waiting
    ? "Wants to show a widget"
    : isPending(call)
      ? "Making a widget"
      : failed
        ? "Couldn't make a widget"
        : call.status === "skipped" || call.status === "cancelled"
          ? "Didn't make a widget"
          : "Made a widget";
  return (
    <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={`${row} hover:bg-surface/40`}
      >
        <WidgetIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">{title}</span>
        <span className="min-w-0 truncate text-text-muted">{arg(call, "title")}</span>
        <Status call={call} extra={failed ? "Didn't work" : undefined} />
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <div className="flex flex-col gap-2.5 px-3.5 pb-3">
          {failed && <p className="text-[12.5px] break-words text-danger">{call.summary}</p>}
          {html ? (
            <pre className={pre}>{html}</pre>
          ) : (
            <p className="text-[12.5px] text-text-faint">It gave no page.</p>
          )}
        </div>
      )}
      <ApprovalBar call={call} what="this widget" />
    </div>
  );
}

/** In a card: pictures of the call that a later one made again. */
function EarlierImages({ images = [] }: { images?: ToolImage[] }) {
  if (images.length === 0) return null;
  return (
    <div>
      <div className={smallLabel}>Earlier version</div>
      <ToolImages images={images} />
    </div>
  );
}

function CheckingImages() {
  return (
    <p role="status" className="thinking-shimmer py-1 text-[13px] text-text-muted">
      Checking the picture…
    </p>
  );
}

function Card({ call, earlier }: { call: ToolCall; earlier?: ToolImage[] }) {
  if (call.name === "calculate") return <CalculateCard call={call} />;
  if (call.name === "widget") return <WidgetCard call={call} />;
  if (call.name === "question") return <QuestionCard call={call} />;
  if (call.name === "task") return <TaskCard call={call} />;
  if (call.name === "web_search") return <WebSearchCard call={call} />;
  if (call.name === "fetch_page") return <FetchPageCard call={call} />;
  if (BROWSER_TOOLS.includes(call.name)) return <BrowserCard call={call} />;
  if (call.name === "run_python") return <PythonCard call={call} earlier={earlier} />;
  if (call.name === "run_command") return <CommandCard call={call} />;
  if (call.name === "skill") return <SkillCard call={call} />;
  if (call.name in FILE_TOOLS) return <FileToolCard call={call} />;
  return <GenericToolCard call={call} earlier={earlier} />;
}

/** A tool call, with the images it returned below it: they show while the card is closed. */
export function ToolCard({ call, pictures }: { call: ToolCall; pictures?: CallPictures }) {
  return (
    <>
      <Card call={call} earlier={pictures?.earlier} />
      {pictures?.checking && <CheckingImages />}
      {!!pictures?.shown.length && <ToolImages images={pictures.shown} />}
      <MadeFiles calls={[call]} />
    </>
  );
}

/** What a call did, in a few words, for the group's one-line summary. */
function kindOf(call: ToolCall): string {
  if (call.name === "web_search") return "web search";
  if (call.name === "fetch_page") return "page read";
  if (BROWSER_TOOLS.includes(call.name)) return "browser";
  if (call.name === "run_python") return "Python run";
  if (call.name === "run_command") return "command";
  if (call.name === "skill") return "skill";
  if (call.name === "draw") return "drawing";
  if (call.name === "diagram") return "diagram";
  if (call.name === "widget") return "widget";
  if (call.name === "todo_write") return "task list";
  if (call.name === "calculate") return "calculation";
  if (call.name === "question") return "question";
  if (call.name === "task") return "helper";
  if (call.name in FILE_TOOLS) return FILE_TOOLS[call.name]!.kind;
  const split = call.name.indexOf("__");
  return split > 0 ? call.name.slice(split + 2) : call.name;
}

function summaryOf(calls: ToolCall[]): string {
  const counts = new Map<string, number>();
  for (const c of calls) counts.set(kindOf(c), (counts.get(kindOf(c)) ?? 0) + 1);
  return [...counts].map(([k, n]) => (n > 1 ? `${k} ×${n}` : k)).join(", ");
}

/**
 * Tool calls with nothing written between them, on one line that opens to show each card.
 * Closed by default; open while a call waits for the user's Run. Images stay visible below.
 */
export function ToolGroup({
  calls,
  pictures,
}: {
  calls: ToolCall[];
  /** By call id. */
  pictures: Map<string, CallPictures>;
}) {
  const waiting = calls.some((c) => c.status === "needs_approval");
  const running = calls.find((c) => c.status === "running") ?? calls.find(isPending);
  const [opened, setOpen] = useState<boolean | null>(null);
  const open = opened ?? waiting;
  const unsure = calls.filter((c) => c.status === "unknown").length;
  const failed = calls.filter((c) => c.ok === false).length - unsure;
  const ms = calls.reduce((t, c) => t + (c.cached ? 0 : (c.durationMs ?? 0)), 0);
  const images = open ? [] : calls.flatMap((c) => pictures.get(c.id)?.shown ?? []);
  const checking = !open && calls.some((c) => pictures.get(c.id)?.checking);
  return (
    <>
      <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          className={`${row} hover:bg-surface/40`}
        >
          <WrenchIcon size={16} className="shrink-0 text-accent" />
          <span className="shrink-0">
            {running ? "Using" : "Used"} {calls.length} tools
          </span>
          <span className="min-w-0 truncate text-text-muted">{summaryOf(calls)}</span>
          {waiting ? (
            <span className="ml-auto shrink-0 pl-2 text-xs text-accent-soft">Waiting for you</span>
          ) : running ? (
            <Running startedAt={running.startedAt} />
          ) : (
            <span className="ml-auto shrink-0 pl-2 text-xs text-text-faint">
              {unsure > 0 && <span className="text-danger">{unsure} cut off · </span>}
              {failed > 0 && <span className="text-danger">{failed} failed · </span>}
              {ms > 0 && seconds(ms)}
            </span>
          )}
          <ChevronDownIcon
            size={12}
            strokeWidth={2.4}
            className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
          />
        </button>
        {open && (
          <div className="flex flex-col gap-2 border-t border-surface-2 bg-surface/20 p-2">
            {calls.map((c) => (
              <ToolCard key={c.id} call={c} pictures={pictures.get(c.id)} />
            ))}
          </div>
        )}
      </div>
      {images.length > 0 && <ToolImages images={images} />}
      {checking && <CheckingImages />}
      {!open && <MadeFiles calls={calls} />}
    </>
  );
}
