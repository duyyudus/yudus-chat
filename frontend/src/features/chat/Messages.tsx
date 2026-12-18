import { useEffect, useRef, useState } from "react";
import {
  BulbIcon,
  CheckIcon,
  ChevronDownIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  CopyIcon,
  PencilIcon,
  RetryIcon,
} from "@/components/icons";
import { Markdown } from "@/components/Markdown";
import type { Sources } from "@/lib/citations";
import type { Msg, Round } from "./store";
import { ToolCard } from "./ToolCards";

const iconBtn =
  "flex size-8 items-center justify-center rounded-lg text-text-faint hover:bg-surface hover:text-text disabled:pointer-events-none disabled:opacity-40";

export interface Branch {
  index: number;
  count: number;
  onPrev: () => void;
  onNext: () => void;
  disabled: boolean;
}

function BranchNav({ branch }: { branch: Branch }) {
  if (branch.count < 2) return null;
  return (
    <div className="flex items-center text-xs text-text-faint tabular-nums">
      <button
        type="button"
        aria-label="Previous version"
        className="flex size-7 items-center justify-center rounded-md hover:bg-surface hover:text-text disabled:opacity-40"
        disabled={branch.disabled || branch.index === 0}
        onClick={branch.onPrev}
      >
        <ChevronLeftIcon size={14} />
      </button>
      <span aria-label={`Version ${branch.index + 1} of ${branch.count}`}>
        {branch.index + 1} / {branch.count}
      </span>
      <button
        type="button"
        aria-label="Next version"
        className="flex size-7 items-center justify-center rounded-md hover:bg-surface hover:text-text disabled:opacity-40"
        disabled={branch.disabled || branch.index === branch.count - 1}
        onClick={branch.onNext}
      >
        <ChevronRightIcon size={14} />
      </button>
    </div>
  );
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      aria-label={label}
      title="Copy"
      onClick={() => {
        void navigator.clipboard.writeText(text).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        });
      }}
      className={iconBtn}
    >
      {copied ? <CheckIcon size={15} /> : <CopyIcon size={15} />}
    </button>
  );
}

interface UserProps {
  message: Msg;
  branch: Branch;
  canEdit: boolean;
  onEdit: (text: string) => void;
}

export function UserBubble({ message, branch, canEdit, onEdit }: UserProps) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(message.content);
  const ref = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!editing || !el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 360)}px`;
  }, [editing, text]);

  if (editing) {
    const submit = () => {
      if (!text.trim()) return;
      setEditing(false);
      if (text.trim() !== message.content.trim()) onEdit(text);
    };
    return (
      <div className="flex flex-col gap-2 self-stretch rounded-[18px] border border-border bg-surface px-4 py-3">
        <textarea
          ref={ref}
          autoFocus
          aria-label="Edit message"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onFocus={(e) => e.target.setSelectionRange(text.length, text.length)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            } else if (e.key === "Escape") {
              setEditing(false);
            }
          }}
          className="block w-full resize-none bg-transparent leading-[1.55] text-text outline-none"
        />
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={() => setEditing(false)}
            className="h-8 rounded-lg border border-border px-3 text-[13px] text-text-soft hover:bg-surface-2"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={submit}
            disabled={!text.trim() || !canEdit}
            className="h-8 rounded-lg bg-accent px-3 text-[13px] font-medium text-white hover:brightness-110 disabled:opacity-40"
          >
            Send
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="group flex flex-col items-end gap-1">
      <div className="max-w-[80%] rounded-[18px] bg-surface px-4 py-3 leading-[1.55] break-words whitespace-pre-wrap">
        {message.content}
      </div>
      <div className="-mr-1 flex items-center gap-0.5 opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 has-[[data-branch]]:opacity-100">
        <CopyButton text={message.content} label="Copy message" />
        <button
          type="button"
          aria-label="Edit message"
          title="Edit"
          disabled={!canEdit}
          onClick={() => {
            setText(message.content);
            setEditing(true);
          }}
          className={iconBtn}
        >
          <PencilIcon size={15} />
        </button>
        {branch.count > 1 && (
          <div data-branch>
            <BranchNav branch={branch} />
          </div>
        )}
      </div>
    </div>
  );
}

function useNow(active: boolean) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

interface ReasoningProps {
  text: string;
  thinkMs?: number;
  thinkStartedAt?: number;
  /** Still being written. */
  live: boolean;
}

function Reasoning({ text, thinkMs, thinkStartedAt, live }: ReasoningProps) {
  const thinking = live && thinkMs === undefined;
  const [open, setOpen] = useState(false);
  const now = useNow(thinking);
  const ms = thinkMs ?? (thinkStartedAt ? now - thinkStartedAt : 0);
  const secs = Math.max(1, Math.round(ms / 1000));
  return (
    <div className="flex flex-col gap-2">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="flex items-center gap-1.5 self-start py-1 text-[13px] text-text-muted hover:text-text"
      >
        <BulbIcon size={14} />
        <span className={thinking ? "thinking-shimmer" : ""}>
          {thinking ? `Thinking… ${secs}s` : `Thought for ${secs}s`}
        </span>
        <ChevronDownIcon size={12} strokeWidth={2.4} className={open ? "rotate-180" : ""} />
      </button>
      {open && (
        <div className="border-l-2 border-border py-0.5 pl-3.5 text-[13.5px] leading-relaxed whitespace-pre-wrap text-text-muted">
          {text}
        </div>
      )}
    </div>
  );
}

function RoundView({ round, sources }: { round: Round; sources?: Sources }) {
  return (
    <>
      {round.reasoning && (
        <Reasoning text={round.reasoning} thinkMs={round.thinkMs ?? 0} live={false} />
      )}
      {round.content.trim() && (
        <div className="reply">
          <Markdown sources={sources}>{round.content}</Markdown>
        </div>
      )}
      {round.calls.map((c) => (
        <ToolCard key={c.id} call={c} />
      ))}
    </>
  );
}

interface AssistantProps {
  message: Msg;
  branch: Branch;
  canRegenerate: boolean;
  onRegenerate: () => void;
  /** Search results on the conversation so far, for `[n]` citations. */
  sources?: Sources;
}

/** Everything the reply wrote, for copying: each round's text and the final text. */
function replyText(m: Msg): string {
  return [...m.rounds.map((r) => r.content), m.content]
    .map((t) => t.trim())
    .filter(Boolean)
    .join("\n\n");
}

export function AssistantReply({
  message,
  branch,
  canRegenerate,
  onRegenerate,
  sources,
}: AssistantProps) {
  const streaming = message.status === "streaming";
  const toolRunning = message.rounds.some((r) =>
    r.calls.some((c) => c.status === "running" || c.status === "needs_approval"),
  );
  const waiting = streaming && !message.content && !message.reasoning && !toolRunning;
  const copyText = replyText(message);
  const stats: string[] = [];
  if (message.usage?.tok_per_s) stats.push(`${message.usage.tok_per_s} tok/s`);
  if (message.usage?.completion_tokens) stats.push(`${message.usage.completion_tokens} tokens`);
  if (message.finishReason === "length") stats.push("hit max tokens");
  if (message.status === "stopped") stats.push("stopped");

  return (
    <article className="flex flex-col gap-3" aria-busy={streaming}>
      {message.rounds.map((r, i) => (
        <RoundView key={i} round={r} sources={sources} />
      ))}
      {message.reasoning && (
        <Reasoning
          text={message.reasoning}
          thinkMs={message.thinkMs}
          thinkStartedAt={message.thinkStartedAt}
          live={streaming}
        />
      )}
      {waiting && (
        <div className="flex items-center gap-1 py-2" aria-label="Waiting for the model">
          <span className="typing-dot" />
          <span className="typing-dot [animation-delay:150ms]" />
          <span className="typing-dot [animation-delay:300ms]" />
        </div>
      )}
      {message.content && (
        <div className="reply">
          <Markdown streaming={streaming} sources={sources}>
            {message.content}
          </Markdown>
        </div>
      )}
      {message.status === "error" && (
        <div
          role="alert"
          className="rounded-xl border border-danger/40 bg-danger/10 px-4 py-3 text-sm text-text"
        >
          {message.error ?? "Something went wrong."}
        </div>
      )}
      {!streaming && (
        <div className="-ml-1.5 flex items-center gap-0.5 text-xs text-text-faint">
          {copyText && <CopyButton text={copyText} label="Copy reply" />}
          <button
            type="button"
            aria-label="Regenerate"
            title="Regenerate"
            onClick={onRegenerate}
            disabled={!canRegenerate}
            className={iconBtn}
          >
            <RetryIcon size={15} />
          </button>
          <BranchNav branch={branch} />
          {stats.length > 0 && <span className="ml-1.5">{stats.join(" · ")}</span>}
          {message.model && (
            <span className="ml-auto truncate pl-3 text-text-faint/80" title="Model">
              {message.model}
            </span>
          )}
        </div>
      )}
    </article>
  );
}
