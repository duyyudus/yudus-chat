import { useEffect, useRef, useState } from "react";
import { ArrowUpIcon, CheckIcon, GlobeIcon, StopIcon, WrenchIcon } from "@/components/icons";

export interface ComposerTool {
  name: string;
  title: string;
  description: string;
  on: boolean;
  /** Asks before each run. */
  asks?: boolean;
  /** The MCP server it comes from. */
  server?: string | null;
}

interface Props {
  placeholder: string;
  streaming: boolean;
  disabled?: boolean;
  disabledReason?: string;
  /** Temporary chat: dashed accent border. */
  temporary?: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  autoFocus?: boolean;
  /** Tools available app-wide, with whether this chat has each on. */
  tools?: ComposerTool[];
  onToggleTools?: (changes: Record<string, boolean>) => void;
}

const pill = "flex h-[34px] items-center gap-1.5 rounded-[10px] border px-3 text-[13px]";
const pillOn = "border-accent bg-accent/14 text-[#F2C2AC]";
const pillOff = "border-border text-text-muted hover:bg-surface-2 hover:text-text";

const WEB_TOOLS = ["web_search", "fetch_page"];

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
  const servers = [...new Set(tools.map((t) => t.server ?? null))];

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
    <div ref={ref} className="relative">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => {
          const top = ref.current?.getBoundingClientRect().top ?? 436;
          setRoom(Math.max(160, Math.min(420, top - 16)));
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
          className="absolute bottom-[calc(100%+8px)] left-0 z-20 w-[320px] overflow-y-auto rounded-xl border border-border bg-surface p-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.4)]"
        >
          {servers.map((server) => {
            const group = tools.filter((t) => (t.server ?? null) === server);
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
                    onClick={() => onToggle({ [t.name]: !t.on })}
                    className="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left hover:bg-surface-2"
                  >
                    <span
                      aria-hidden="true"
                      className={`mt-0.5 flex size-4 shrink-0 items-center justify-center rounded border ${
                        t.on ? "border-accent bg-accent text-white" : "border-border"
                      }`}
                    >
                      {t.on && <CheckIcon size={11} strokeWidth={3} />}
                    </span>
                    <span className="min-w-0">
                      <span className="flex items-center gap-1.5 font-mono text-[12.5px] text-text">
                        <span className="truncate">
                          {t.server ? t.name.slice(t.server.length + 2) || t.name : t.name}
                        </span>
                        {t.asks && (
                          <span className="shrink-0 rounded border border-border px-1 font-sans text-[10.5px] text-text-muted">
                            asks first
                          </span>
                        )}
                      </span>
                      <span className="line-clamp-2 block text-[12px] leading-snug text-text-faint">
                        {t.description}
                      </span>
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

export function Composer({
  placeholder,
  streaming,
  disabled,
  disabledReason,
  temporary,
  onSend,
  onStop,
  autoFocus,
  tools = [],
  onToggleTools,
}: Props) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);

  // Grow with the text, up to MAX_HEIGHT, then scroll.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
  }, [text]);

  useEffect(() => {
    if (autoFocus) ref.current?.focus();
  }, [autoFocus]);

  const canSend = !disabled && !streaming && text.trim().length > 0;
  const webTools = tools.filter((t) => WEB_TOOLS.includes(t.name));
  const webOn = webTools.some((t) => t.name === "web_search" && t.on);

  const submit = () => {
    if (!canSend) return;
    onSend(text);
    setText("");
  };

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      className={`mx-auto w-full max-w-[760px] rounded-[20px] border bg-surface pt-3 pr-3 pb-2.5 pl-4 shadow-[0_6px_24px_rgba(0,0,0,0.25)] ${
        temporary ? "border-dashed border-accent/70" : "border-border"
      }`}
    >
      <textarea
        ref={ref}
        rows={2}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            submit();
          }
        }}
        placeholder={placeholder}
        aria-label="Message"
        className="block w-full resize-none bg-transparent text-[15px] leading-normal text-text outline-none placeholder:text-text-faint"
      />
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
        {onToggleTools && webTools.length > 0 && (
          <button
            type="button"
            aria-pressed={webOn}
            onClick={() => onToggleTools(Object.fromEntries(webTools.map((t) => [t.name, !webOn])))}
            title={webOn ? "Web search is on for this chat" : "Turn on web search for this chat"}
            className={`${pill} ${webOn ? pillOn : pillOff}`}
          >
            <GlobeIcon size={15} />
            Web search
          </button>
        )}
        {onToggleTools && tools.length > 0 && <ToolsMenu tools={tools} onToggle={onToggleTools} />}
        {disabledReason && <span className="text-xs text-text-faint">{disabledReason}</span>}
        {streaming ? (
          <button
            type="button"
            onClick={onStop}
            aria-label="Stop generating"
            title="Stop"
            className="ml-auto flex size-9 items-center justify-center rounded-[10px] bg-text text-bg hover:opacity-90"
          >
            <StopIcon />
          </button>
        ) : (
          <button
            type="submit"
            disabled={!canSend}
            aria-label="Send"
            title="Send (Enter)"
            className="ml-auto flex size-9 items-center justify-center rounded-[10px] bg-accent text-white hover:brightness-110 disabled:opacity-40"
          >
            <ArrowUpIcon size={16} />
          </button>
        )}
      </div>
    </form>
  );
}
