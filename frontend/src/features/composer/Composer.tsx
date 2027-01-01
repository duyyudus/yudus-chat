import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import {
  ArrowUpIcon,
  BulbIcon,
  CheckIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  PageIcon,
  PaperclipIcon,
  PlusIcon,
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

/** Whether a tool that asks first does so in this chat. */
export type ToolPermission = "manual" | "auto" | "allowed";

const PERMISSIONS: { value: ToolPermission; label: string; tip: string }[] = [
  { value: "manual", label: "Manual", tip: "Asks you before each run" },
  { value: "auto", label: "Auto", tip: "The model decides which runs to ask you about" },
  { value: "allowed", label: "Allowed", tip: "Runs without asking in this chat" },
];

export interface ComposerTool {
  name: string;
  title: string;
  description: string;
  on: boolean;
  /** For a tool that asks first. */
  permission?: ToolPermission;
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
  onPermission?: (tools: string[], to: ToolPermission) => void;
  /** Set when the model is marked as not handling tools: Tools is greyed out in the menu. */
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

const THINK_MODES: { mode: ThinkMode; label: string; tip: string }[] = [
  { mode: "auto", label: "Auto", tip: "The model decides (nothing is sent)" },
  { mode: "on", label: "On", tip: "Think before each reply" },
  { mode: "off", label: "Off", tip: "Reply without thinking" },
];

const menuRow =
  "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[13.5px] text-text";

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

/** The chat's tools, each with its switch. */
function ToolSwitches({
  tools,
  onToggle,
  onPermission,
}: {
  tools: ComposerTool[];
  onToggle: (changes: Record<string, boolean>) => void;
  onPermission?: (tools: string[], to: ToolPermission) => void;
}) {
  // Headings: an MCP server, or a group of built-in tools; null for the other built-in ones.
  const headingOf = (t: ComposerTool) => t.server ?? t.group ?? null;
  const servers = [...new Set(tools.map(headingOf))];
  return (
    <>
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
                  onClick={() => onToggle(Object.fromEntries(group.map((t) => [t.name, !allOn])))}
                  className="text-link hover:underline"
                >
                  {allOn ? "None" : "All"}
                </button>
              </div>
            )}
            {group.map((t) => (
              <div key={t.name} className="flex items-center rounded-lg hover:bg-surface-2">
                <button
                  type="button"
                  role="menuitemcheckbox"
                  aria-checked={t.on}
                  data-tip={t.description}
                  data-tip-side="right"
                  onClick={() => onToggle({ [t.name]: !t.on })}
                  className="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left"
                >
                  <span
                    aria-hidden="true"
                    className={`flex size-4 shrink-0 items-center justify-center rounded border ${
                      t.on ? "border-accent bg-accent text-on-accent" : "border-border"
                    }`}
                  >
                    {t.on && <CheckIcon size={11} strokeWidth={3} />}
                  </span>
                  <span className="truncate font-mono text-[12.5px] text-text">
                    {t.server ? t.name.slice(t.server.length + 2) || t.name : t.name}
                  </span>
                </button>
                {t.permission && t.on && onPermission && (
                  <PermissionSelect
                    label={`Permission for ${t.name}`}
                    value={t.permission}
                    onChange={(to) => onPermission([t.name], to)}
                  />
                )}
              </div>
            ))}
          </div>
        );
      })}
    </>
  );
}

function PermissionSelect({
  label,
  value,
  onChange,
}: {
  label: string;
  /** null: of several tools, which differ. */
  value: ToolPermission | null;
  onChange: (to: ToolPermission) => void;
}) {
  return (
    <select
      aria-label={label}
      value={value ?? "mixed"}
      onChange={(e) => onChange(e.target.value as ToolPermission)}
      data-tip={PERMISSIONS.find((p) => p.value === value)?.tip ?? "Not the same for all"}
      data-tip-side="right"
      className={`mr-1.5 h-6 w-[80px] shrink-0 rounded-md border border-border bg-bg px-1 text-[11.5px] ${
        !value || value === "manual" ? "text-text-muted" : "text-accent-soft"
      }`}
    >
      {value === null && (
        <option value="mixed" disabled hidden>
          Mixed
        </option>
      )}
      {PERMISSIONS.map((p) => (
        <option key={p.value} value={p.value} className="text-text">
          {p.label}
        </option>
      ))}
    </select>
  );
}

/** The `+` menu: attach files, the chat's tools (a page of their own in it), thinking. */
function AddMenu({
  vision,
  onAttach,
  tools,
  onToggleTools,
  onPermission,
  toolsOffReason,
  think,
  onThink,
}: Pick<Props, "vision" | "onToggleTools" | "onPermission" | "toolsOffReason" | "onThink"> & {
  onAttach: () => void;
  tools: ComposerTool[];
  think: ThinkMode;
}) {
  const [page, setPage] = useState<"main" | "tools" | null>(null);
  // The menu opens upwards: never taller than the room above the button.
  const [room, setRoom] = useState(420);
  const ref = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  const toolsRow = useRef<HTMLButtonElement>(null);
  const open = page !== null;
  const count = tools.filter((t) => t.on).length;
  // Tools that are off get the choice for all too, but don't show in it: theirs isn't on screen.
  const asking = tools.filter((t) => t.permission);
  const permissions = new Set(asking.filter((t) => t.on).map((t) => t.permission!));
  const hasTools = !!onToggleTools && tools.length > 0;
  const showTools = page === "tools" && hasTools && !toolsOffReason;
  // "Files, tools and thinking", or what there is of it.
  const tip = ["Files", hasTools && "tools", onThink && "thinking"]
    .filter(Boolean)
    .join(", ")
    .replace(/, (\w+)$/, " and $1");

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setPage(null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing) return;
      setPage(null);
      // Shift+Esc goes on to the message box, and Esc in a dialog over the menu to the dialog.
      if (e.shiftKey || document.querySelector('[aria-modal="true"]')) return;
      e.preventDefault(); // closes just the menu
      // A click beside the buttons in the menu leaves the focus on the body.
      const at = document.activeElement;
      if (!at || at === document.body || ref.current?.contains(at)) button.current?.focus();
    };
    document.addEventListener("mousedown", onDown);
    // Before a side chat's popup or the message box takes the key.
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  /** Changes the page; the focus goes along, as the row that had it is gone. */
  const turn = (to: "main" | "tools") => {
    flushSync(() => setPage(to));
    (to === "tools" ? back : toolsRow).current?.focus();
  };

  return (
    // In a side chat's popup the menu is placed by the whole composer, to fit the popup.
    <div ref={ref} className="relative in-data-side:static">
      <button
        ref={button}
        type="button"
        aria-label="Add files, tools and more"
        aria-haspopup="menu"
        aria-expanded={open}
        data-tip={open ? undefined : tip}
        onClick={() => {
          const popup = ref.current?.closest("[data-side]");
          const under = popup ? ref.current?.closest("form") : ref.current;
          setRoom(roomAbove(under, { least: 160, most: 420 }));
          setPage(open ? null : "main");
        }}
        className={`-ml-1.5 flex size-[34px] items-center justify-center rounded-[10px] text-text hover:bg-surface-2 ${
          open ? "bg-surface-2" : ""
        }`}
      >
        <PlusIcon size={20} />
      </button>
      {open && (
        <div
          role="menu"
          aria-label={showTools ? "Tools" : "Add"}
          style={{ maxHeight: room }}
          className="absolute bottom-[calc(100%+8px)] -left-1.5 z-20 flex w-[280px] max-w-[calc(100vw-32px)] flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-[0_12px_32px_rgba(0,0,0,0.4)] in-data-side:left-0 in-data-side:max-w-full"
        >
          {showTools ? (
            <>
              <div className="shrink-0 border-b border-border p-1.5">
                <button
                  ref={back}
                  type="button"
                  role="menuitem"
                  aria-label="Back"
                  onClick={() => turn("main")}
                  className={`${menuRow} hover:bg-surface-2`}
                >
                  <ChevronLeftIcon size={16} className="text-text-muted" />
                  Tools
                  <span className="ml-auto text-[12.5px] text-text-faint">{count} on</span>
                </button>
                {onPermission && permissions.size > 0 && (
                  <div className="flex items-center justify-between py-1 pl-2.5 text-[12.5px] text-text-muted">
                    All that need permission
                    <PermissionSelect
                      label="Permission for all tools"
                      value={permissions.size === 1 ? [...permissions][0]! : null}
                      onChange={(to) =>
                        onPermission(
                          asking.map((t) => t.name),
                          to,
                        )
                      }
                    />
                  </div>
                )}
              </div>
              <div className="min-h-0 overflow-y-auto p-1.5">
                <ToolSwitches tools={tools} onToggle={onToggleTools} onPermission={onPermission} />
              </div>
            </>
          ) : (
            <div className="min-h-0 overflow-y-auto p-1.5">
              <button
                type="button"
                role="menuitem"
                data-tip={
                  vision === false
                    ? "PDF, Office or text files (this model doesn't take images)"
                    : "Images, PDF, Office or text files (or drop / paste them)"
                }
                data-tip-side="right"
                onClick={() => {
                  setPage(null);
                  onAttach();
                }}
                className={`${menuRow} hover:bg-surface-2`}
              >
                <PaperclipIcon size={16} className="text-text-muted" />
                Attach files
              </button>
              {hasTools && (
                <button
                  ref={toolsRow}
                  type="button"
                  role="menuitem"
                  aria-haspopup={toolsOffReason ? undefined : "menu"}
                  aria-disabled={!!toolsOffReason} // not `disabled`: the reason must be reachable
                  data-tip={toolsOffReason}
                  data-tip-side="right"
                  onClick={() => !toolsOffReason && turn("tools")}
                  className={`${menuRow} ${toolsOffReason ? "opacity-45" : "hover:bg-surface-2"}`}
                >
                  <WrenchIcon size={16} className="text-text-muted" />
                  Tools
                  <span className="ml-auto flex items-center gap-1 text-[12.5px] text-text-faint">
                    {toolsOffReason ? "off" : `${count} on`}
                    {!toolsOffReason && <ChevronRightIcon size={14} />}
                  </span>
                </button>
              )}
              {onThink && (
                <div role="group" aria-label="Thinking" className={menuRow}>
                  <BulbIcon size={16} className="text-text-muted" />
                  Think
                  <span className="ml-auto flex rounded-lg border border-border p-0.5">
                    {THINK_MODES.map(({ mode, label, tip }) => (
                      <button
                        key={mode}
                        type="button"
                        role="menuitemradio"
                        aria-checked={think === mode}
                        data-tip={tip}
                        data-tip-side="bottom"
                        onClick={() => onThink(mode)}
                        className={`rounded-md px-2 py-0.5 text-[12.5px] ${
                          think === mode
                            ? "bg-accent/14 text-accent-soft"
                            : "text-text-muted hover:text-text"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </span>
                </div>
              )}
            </div>
          )}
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
  onPermission,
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
          if (e.defaultPrevented) return; // Esc that closed the + menu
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
        <AddMenu
          vision={vision}
          onAttach={() => {
            ref.current?.focus(); // where it is once the files are picked
            pickRef.current?.click();
          }}
          tools={tools}
          onToggleTools={onToggleTools}
          onPermission={onPermission}
          toolsOffReason={toolsOffReason}
          think={think}
          onThink={onThink}
        />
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
            className="ml-auto flex size-9 items-center justify-center rounded-[10px] bg-accent text-on-accent hover:brightness-110 disabled:opacity-40"
          >
            <ArrowUpIcon size={16} />
          </button>
        )}
      </div>
    </form>
  );
}
