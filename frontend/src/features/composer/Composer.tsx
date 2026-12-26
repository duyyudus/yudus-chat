import { useEffect, useRef, useState } from "react";
import {
  ArrowUpIcon,
  BulbIcon,
  CheckIcon,
  GlobeIcon,
  PageIcon,
  PaperclipIcon,
  StopIcon,
  WrenchIcon,
  XIcon,
} from "@/components/icons";
import { BlobImage } from "@/components/BlobImage";
import type { ThinkMode } from "@/lib/api";
import {
  fileTokens,
  formatBytes,
  MAX_FILES,
  SCAN_PAGES,
  TEXT_FILE_LIMIT,
  type PendingFile,
} from "@/lib/files";
import { formatTokens } from "@/lib/models";
import { attach, isReady, nothing, takeFile, tooMany, type Typed } from "./attach";
import { matchSkills, slashQuery, type SlashSkill } from "./slash";

export interface ComposerTool {
  name: string;
  title: string;
  description: string;
  on: boolean;
  /** Asks before each run. */
  asks?: boolean;
  /** The MCP server it comes from. */
  server?: string | null;
  /** Built-in tools shown under one heading ("Files"). */
  group?: string | null;
}

interface Props {
  placeholder: string;
  streaming: boolean;
  /** Stop was pressed; a change under way is still being finished. */
  stopping?: boolean;
  /** Stop was pressed, but the backend didn't answer. */
  stopFailed?: boolean;
  /** Why nothing can be sent for now. */
  held?: string | null;
  disabled?: boolean;
  disabledReason?: string;
  /** Temporary chat: dashed accent border. */
  temporary?: boolean;
  onSend: (text: string, files: PendingFile[]) => void;
  onStop: () => void;
  autoFocus?: boolean;
  /** Tools available app-wide, with whether this chat has each on. */
  tools?: ComposerTool[];
  onToggleTools?: (changes: Record<string, boolean>) => void;
  /** Set when the model is marked as not handling tools: the toggles are greyed out. */
  toolsOffReason?: string;
  /** Whether the model takes images; null when unknown (images are allowed). */
  vision?: boolean | null;
  /** Tokens left in the model's context; null when unknown. */
  contextFree?: number | null;
  /** The Think control; leave `onThink` out to hide it (models known not to reason). */
  think?: ThinkMode;
  onThink?: (mode: ThinkMode) => void;
  /** Skills the chat uses, to pick one from by typing `/`. */
  skills?: SlashSkill[];
  /** The list of skills was opened: a good time to look for new ones. */
  onSlash?: () => void;
  /** What is in the box. */
  typed: Typed;
  onType: (change: (typed: Typed) => Typed) => void;
  /** A message that was stopped before it was sent: taken back into the box. */
  unsent?: Pick<Typed, "text" | "files"> | null;
  onTakeUnsent?: () => Pick<Typed, "text" | "files"> | null;
}

const THINK_NEXT: Record<ThinkMode, ThinkMode> = { auto: "on", on: "off", off: "auto" };
const THINK_TITLE: Record<ThinkMode, string> = {
  auto: "Thinking: the model decides (nothing is sent). Click to turn it on.",
  on: "Thinking: on. Click to turn it off.",
  off: "Thinking: off. Click to let the model decide.",
};

const pill = "flex h-[34px] items-center gap-1.5 rounded-[10px] border px-3 text-[13px]";
const pillOn = "border-accent bg-accent/14 text-accent-soft";
const pillOff = "border-border text-text-muted hover:bg-surface-2 hover:text-text";

const WEB_TOOLS = ["web_search", "fetch_page"];

/** How tall a menu that opens above `el` can be, in the window or a side chat's popup. It leaves
 * the title bar free, unless it would be lower than `least`. */
function roomAbove(
  el: Element | null | undefined,
  { least, most }: { least: number; most: number },
) {
  if (!el) return most;
  const edge = el.closest("[data-side]")?.getBoundingClientRect().top ?? 0;
  const above = el.getBoundingClientRect().top - edge;
  return Math.max(Math.min(least, above - 16), Math.min(most, above - 64));
}

function ToolsMenu({
  tools,
  onToggle,
}: {
  tools: ComposerTool[];
  onToggle: (changes: Record<string, boolean>) => void;
}) {
  const [open, setOpen] = useState(false);
  // The menu opens upwards: never taller than the room above the button.
  const [room, setRoom] = useState(420);
  const ref = useRef<HTMLDivElement>(null);
  const count = tools.filter((t) => t.on).length;
  // Headings: an MCP server, or a group of built-in tools; null for the other built-in ones.
  const headingOf = (t: ComposerTool) => t.server ?? t.group ?? null;
  const servers = [...new Set(tools.map(headingOf))];

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    // In a side chat's popup the menu is placed by the whole composer, to fit the popup.
    <div
      ref={ref}
      className="relative in-data-side:static"
      onKeyDown={(e) => {
        if (e.key === "Escape" && open) e.preventDefault(); // closes just the menu
      }}
    >
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => {
          const popup = ref.current?.closest("[data-side]");
          const under = popup ? ref.current?.closest("form") : ref.current;
          setRoom(roomAbove(under, { least: 160, most: 420 }));
          setOpen(!open);
        }}
        className={`${pill} ${count > 0 ? pillOn : pillOff}`}
      >
        <WrenchIcon size={15} />
        Tools{count > 0 ? ` · ${count}` : ""}
      </button>
      {open && (
        <div
          role="menu"
          style={{ maxHeight: room }}
          className="absolute bottom-[calc(100%+8px)] left-0 z-20 w-[280px] in-data-side:max-w-full overflow-y-auto rounded-xl border border-border bg-surface p-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.4)]"
        >
          {servers.map((server) => {
            const group = tools.filter((t) => headingOf(t) === server);
            const allOn = group.every((t) => t.on);
            return (
              <div key={server ?? ""} role="group" aria-label={server ?? "Built-in tools"}>
                {server && (
                  <div className="mt-1 flex items-center justify-between px-2.5 pt-1.5 pb-1 text-[11.5px] text-text-faint">
                    <span className="tracking-wide uppercase">{server}</span>
                    <button
                      type="button"
                      onClick={() =>
                        onToggle(Object.fromEntries(group.map((t) => [t.name, !allOn])))
                      }
                      className="text-link hover:underline"
                    >
                      {allOn ? "None" : "All"}
                    </button>
                  </div>
                )}
                {group.map((t) => (
                  <button
                    key={t.name}
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={t.on}
                    data-tip={t.description}
                    data-tip-side="right"
                    onClick={() => onToggle({ [t.name]: !t.on })}
                    className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left hover:bg-surface-2"
                  >
                    <span
                      aria-hidden="true"
                      className={`flex size-4 shrink-0 items-center justify-center rounded border ${
                        t.on ? "border-accent bg-accent text-white" : "border-border"
                      }`}
                    >
                      {t.on && <CheckIcon size={11} strokeWidth={3} />}
                    </span>
                    <span className="flex min-w-0 items-center gap-1.5 font-mono text-[12.5px] text-text">
                      <span className="truncate">
                        {t.server ? t.name.slice(t.server.length + 2) || t.name : t.name}
                      </span>
                      {t.asks && (
                        <span className="shrink-0 rounded border border-border px-1 font-sans text-[10.5px] text-text-muted">
                          asks first
                        </span>
                      )}
                    </span>
                  </button>
                ))}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

const MAX_HEIGHT = 240;

function SkillMenu({
  skills,
  active,
  room,
  onActive,
  onPick,
}: {
  skills: SlashSkill[];
  active: number;
  room: number;
  onActive: (i: number) => void;
  onPick: (s: SlashSkill) => void;
}) {
  const list = useRef<HTMLUListElement>(null);
  useEffect(() => {
    list.current?.children[active]?.scrollIntoView({ block: "nearest" });
  }, [active]);
  return (
    <ul
      ref={list}
      id="skill-menu"
      role="listbox"
      aria-label="Skills"
      style={{ maxHeight: room }}
      className="absolute inset-x-0 bottom-[calc(100%+8px)] z-20 overflow-y-auto rounded-xl border border-border bg-surface p-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.4)]"
    >
      {skills.map((s, i) => (
        <li
          key={s.name}
          id={`skill-menu-${i}`}
          role="option"
          aria-selected={i === active}
          onMouseMove={() => onActive(i)}
          // Not click: the box would lose the focus first.
          onMouseDown={(e) => {
            e.preventDefault();
            onPick(s);
          }}
          className="flex cursor-pointer items-baseline gap-3 rounded-lg px-2.5 py-1.5 aria-selected:bg-surface-2"
        >
          <span className="max-w-[50%] shrink-0 truncate font-mono text-[12.5px] text-text">
            /{s.name}
          </span>
          <span className="min-w-0 truncate text-[12.5px] text-text-faint">{s.description}</span>
          {s.inFolder && (
            <span className="ml-auto shrink-0 text-[11.5px] text-text-faint">this folder</span>
          )}
        </li>
      ))}
    </ul>
  );
}

export function Composer({
  placeholder,
  streaming,
  stopping,
  stopFailed,
  held,
  disabled,
  disabledReason,
  temporary,
  onSend,
  onStop,
  autoFocus,
  tools = [],
  onToggleTools,
  toolsOffReason,
  vision = null,
  contextFree = null,
  think = "auto",
  onThink,
  skills = [],
  onSlash,
  typed,
  onType,
  unsent,
  onTakeUnsent,
}: Props) {
  const { text, files, reading, fileErr } = typed;
  const setText = (text: string) => onType((cur) => ({ ...cur, text }));
  const [dragging, setDragging] = useState(false);
  // The list of skills, while the text is `/` and the start of a name. Esc closes it until the
  // text changes.
  const [active, setActive] = useState(0);
  const [closed, setClosed] = useState(false);
  const [room, setRoom] = useState(300);
  const query = closed ? null : slashQuery(text);
  const matches = query === null ? [] : matchSkills(skills, query);
  const at = Math.min(active, matches.length - 1);
  const ref = useRef<HTMLTextAreaElement>(null);
  const pickRef = useRef<HTMLInputElement>(null);

  const addFiles = (list: FileList) => void attach([...list], onType, vision);
  const removeFile = (key: string) => takeFile(typed, key, onType);

  useEffect(() => {
    if (!unsent) return;
    queueMicrotask(() => {
      const back = onTakeUnsent?.(); // nothing the second time
      if (!back) return;
      // Before what was typed since.
      onType((cur) => ({
        ...cur,
        text: [back.text, cur.text].filter((t) => t.trim()).join("\n\n"),
        files: [...back.files, ...cur.files],
      }));
    });
  }, [unsent, onTakeUnsent, onType]);

  // Grow with the text, up to MAX_HEIGHT, then scroll.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
  }, [text]);

  useEffect(() => {
    const el = ref.current;
    if (!autoFocus || !el) return;
    el.focus();
    // Prefilled text: the caret goes after it, ready to add the next question.
    const end = el.value.length;
    el.setSelectionRange(end, end);
    el.scrollTop = el.scrollHeight;
  }, [autoFocus]);

  const extra = tooMany(typed);
  const canSend = !disabled && !streaming && isReady(typed);
  const tokens = files.reduce((n, f) => n + fileTokens(f), 0);
  const cut = files.filter((f) => (f.chars ?? 0) > TEXT_FILE_LIMIT).map((f) => f.name);
  const scans = files.filter((f) => f.scan).map((f) => f.name);
  // These can open attached files, whole.
  const opens = tools.some((t) => ["run_python", "run_command"].includes(t.name) && t.on);
  const webTools = tools.filter((t) => WEB_TOOLS.includes(t.name));
  const webOn = webTools.some((t) => t.name === "web_search" && t.on);

  const submit = () => {
    if (!canSend) return;
    onType(() => nothing()); // first, as what can't be sent comes back
    onSend(text, files);
  };

  const type = (value: string) => {
    if (slashQuery(value) !== null && slashQuery(text) === null) {
      onSlash?.();
      // The list opens upwards: never taller than the room there is.
      setRoom(roomAbove(ref.current?.form, { least: 120, most: 300 }));
    }
    setText(value);
    setActive(0);
    setClosed(false);
  };
  const pick = (s: SlashSkill) => type(`/${s.name} `);
  /** Keys for the list of skills; true when it took this one. */
  const menuKey = (e: React.KeyboardEvent): boolean => {
    const s = matches[at];
    if (!s || e.nativeEvent.isComposing) return false;
    if (e.key === "ArrowDown") setActive((at + 1) % matches.length);
    else if (e.key === "ArrowUp") setActive((at + matches.length - 1) % matches.length);
    else if (e.key === "Escape" && !e.shiftKey) setClosed(true);
    else if (e.key === "Tab" && !e.shiftKey) pick(s);
    // A name typed in full is sent as it is.
    else if (e.key === "Enter" && !e.shiftKey && s.name.toLowerCase() !== query?.toLowerCase())
      pick(s);
    else return false;
    e.preventDefault();
    return true;
  };

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      onDragOver={(e) => {
        if (!e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={(e) => {
        if (!e.dataTransfer.files.length) return;
        e.preventDefault();
        setDragging(false);
        addFiles(e.dataTransfer.files);
      }}
      className={`relative mx-auto w-full max-w-(--chat-width) rounded-[20px] border bg-surface pt-3 pr-3 pb-2.5 pl-4 shadow-[0_6px_24px_rgba(0,0,0,0.25)] ${
        dragging ? "border-accent" : temporary ? "border-dashed border-accent/70" : "border-border"
      }`}
    >
      {matches.length > 0 && (
        <SkillMenu skills={matches} active={at} room={room} onActive={setActive} onPick={pick} />
      )}
      {dragging && (
        <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center rounded-[20px] bg-surface/90 text-[14px] text-text-soft">
          Drop files to attach
        </div>
      )}
      {files.length > 0 && (
        <ul aria-label="Attached files" className="mb-2 flex flex-wrap gap-2">
          {files.map((f) => (
            <li
              key={f.key}
              className="group/file relative flex items-center gap-2 rounded-xl border border-border bg-bg p-1 pr-2 text-[12.5px]"
            >
              {f.preview ? (
                <BlobImage blob={f.preview} alt="" className="size-10 rounded-lg object-cover" />
              ) : (
                <span className="flex size-10 items-center justify-center rounded-lg bg-surface-2">
                  <PageIcon size={17} className="text-accent" />
                </span>
              )}
              <span className="max-w-[160px] min-w-0">
                <span className="block truncate text-text">{f.name}</span>
                <span className="block text-[11px] text-text-faint">
                  {f.chars ? `~${formatTokens(fileTokens(f))} tokens` : formatBytes(f.size)}
                </span>
              </span>
              <button
                type="button"
                aria-label={`Remove ${f.name}`}
                onClick={() => removeFile(f.key)}
                className="flex size-6 items-center justify-center rounded-md text-text-faint hover:bg-surface-2 hover:text-text"
              >
                <XIcon size={13} />
              </button>
            </li>
          ))}
        </ul>
      )}
      <textarea
        ref={ref}
        data-composer
        rows={2}
        value={text}
        onChange={(e) => type(e.target.value)}
        aria-controls={matches.length ? "skill-menu" : undefined}
        aria-activedescendant={matches.length ? `skill-menu-${at}` : undefined}
        onKeyDown={(e) => {
          if (menuKey(e)) return;
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            submit();
          } else if (e.key === "Escape" && streaming && !e.shiftKey) {
            e.preventDefault();
            onStop();
          }
        }}
        onPaste={(e) => {
          if (e.clipboardData.files.length) {
            e.preventDefault();
            addFiles(e.clipboardData.files);
          }
        }}
        placeholder={placeholder}
        aria-label="Message"
        className="block w-full resize-none bg-transparent text-[15px] leading-normal text-text outline-none placeholder:text-text-faint"
      />
      {reading.length > 0 && (
        <p role="status" className="mb-1 flex flex-wrap gap-x-3 text-[12.5px] text-text-faint">
          {reading.length === 1 ? "Reading the file…" : "Reading files…"}
          {reading.map((r) => (
            <span key={r.key} className="flex items-center gap-1">
              <span className="max-w-[200px] truncate">{r.name}</span>
              <button
                type="button"
                aria-label={`Remove ${r.name}`}
                onClick={() => removeFile(r.key)}
                className="flex size-5 items-center justify-center rounded hover:bg-surface-2 hover:text-text"
              >
                <XIcon size={12} />
              </button>
            </span>
          ))}
        </p>
      )}
      {cut.length > 0 && (
        <p className="mb-1 text-[12.5px] text-text-muted">
          Only the first {TEXT_FILE_LIMIT.toLocaleString()} characters of {cut.join(", ")} will be
          sent.{opens && " Tools can open the whole file."}
        </p>
      )}
      {scans.length > 0 && (
        <p className="mb-1 text-[12.5px] text-text-muted">
          {scans.join(", ")}: no text, probably a scan. The model gets pictures of up to{" "}
          {SCAN_PAGES} pages.
        </p>
      )}
      {contextFree !== null && tokens > contextFree && (
        <p role="status" className="mb-1 text-[12.5px] text-danger">
          The attached text (~{formatTokens(tokens)} tokens) probably won't fit: this model has ~
          {formatTokens(contextFree)} tokens of context left.
        </p>
      )}
      {(extra > 0 || fileErr) && (
        <p role="alert" className="mb-1 text-[12.5px] text-danger">
          {extra > 0
            ? `${files.length + reading.length} files, but a message can have ${MAX_FILES}. Remove ${extra} to send it.`
            : fileErr}
        </p>
      )}
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
        <input
          ref={pickRef}
          type="file"
          multiple
          hidden
          aria-hidden="true"
          tabIndex={-1}
          onChange={(e) => {
            if (e.target.files) addFiles(e.target.files);
            e.target.value = "";
          }}
        />
        <button
          type="button"
          aria-label="Attach files"
          data-tip={
            vision === false
              ? "Attach PDF, Office or text files (this model doesn't take images)"
              : "Attach images, PDF, Office or text files (or drop / paste them)"
          }
          onClick={() => pickRef.current?.click()}
          className="flex size-[34px] items-center justify-center rounded-[10px] border border-border text-text-muted hover:bg-surface-2 hover:text-text"
        >
          <PaperclipIcon size={16} />
        </button>
        {onToggleTools && webTools.length > 0 && (
          <button
            type="button"
            aria-pressed={webOn}
            disabled={!!toolsOffReason}
            onClick={() => onToggleTools(Object.fromEntries(webTools.map((t) => [t.name, !webOn])))}
            data-tip={
              toolsOffReason ??
              (webOn ? "Web search is on for this chat" : "Turn on web search for this chat")
            }
            className={`${pill} ${webOn && !toolsOffReason ? pillOn : pillOff} disabled:opacity-45`}
          >
            <GlobeIcon size={15} />
            Web search
          </button>
        )}
        {onToggleTools && tools.length > 0 && !toolsOffReason && (
          <ToolsMenu tools={tools} onToggle={onToggleTools} />
        )}
        {onThink && (
          <button
            type="button"
            onClick={() => onThink(THINK_NEXT[think])}
            data-tip={THINK_TITLE[think]}
            aria-label={`Thinking: ${think}`}
            className={`${pill} ${think === "on" ? pillOn : pillOff}`}
          >
            <BulbIcon size={15} />
            Think
            <span className={think === "auto" ? "text-text-faint" : ""}>
              {think === "auto" ? "auto" : think}
            </span>
          </button>
        )}
        {held && !streaming && (
          <span role="status" className="text-xs text-text-faint">
            {held}
          </span>
        )}
        {disabledReason && <span className="text-xs text-text-faint">{disabledReason}</span>}
        {streaming ? (
          <>
            {stopping && (
              <span role="status" className="ml-auto text-xs text-text-faint">
                Stopping…
              </span>
            )}
            {stopFailed && !stopping && (
              <span role="alert" className="ml-auto text-xs text-danger">
                Couldn't confirm the stop. Try again
              </span>
            )}
            <button
              type="button"
              onClick={onStop}
              disabled={stopping}
              aria-label="Stop generating"
              data-tip={stopping ? "Finishing what it was doing" : "Stop"}
              className={`${stopping || stopFailed ? "" : "ml-auto"} flex size-9 items-center justify-center rounded-[10px] bg-text text-bg hover:opacity-90 disabled:opacity-40`}
            >
              <StopIcon />
            </button>
          </>
        ) : (
          <button
            type="submit"
            disabled={!canSend}
            aria-label="Send"
            data-tip="Send (Enter)"
            className="ml-auto flex size-9 items-center justify-center rounded-[10px] bg-accent text-white hover:brightness-110 disabled:opacity-40"
          >
            <ArrowUpIcon size={16} />
          </button>
        )}
      </div>
    </form>
  );
}
