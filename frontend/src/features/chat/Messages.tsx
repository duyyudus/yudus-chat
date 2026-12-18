import { useEffect, useState } from "react";
import { BulbIcon, CheckIcon, ChevronDownIcon, CopyIcon, RetryIcon } from "@/components/icons";
import { Markdown } from "@/components/Markdown";
import type { AssistantMessage, UserMessage } from "./store";

export function UserBubble({ message }: { message: UserMessage }) {
  return (
    <div className="max-w-[80%] self-end rounded-[18px] bg-surface px-4 py-3 leading-[1.55] break-words whitespace-pre-wrap">
      {message.content}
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

function Reasoning({ message }: { message: AssistantMessage }) {
  const thinking = message.status === "streaming" && message.thinkMs === undefined;
  const [open, setOpen] = useState(false);
  const now = useNow(thinking);
  const ms = message.thinkMs ?? (message.thinkStartedAt ? now - message.thinkStartedAt : 0);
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
          {message.reasoning}
        </div>
      )}
    </div>
  );
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      aria-label="Copy reply"
      title="Copy"
      onClick={() => {
        void navigator.clipboard.writeText(text).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        });
      }}
      className="flex size-8 items-center justify-center rounded-lg text-text-faint hover:bg-surface hover:text-text"
    >
      {copied ? <CheckIcon size={15} /> : <CopyIcon size={15} />}
    </button>
  );
}

interface AssistantProps {
  message: AssistantMessage;
  isLast: boolean;
  onRetry: () => void;
}

export function AssistantReply({ message, isLast, onRetry }: AssistantProps) {
  const streaming = message.status === "streaming";
  const waiting = streaming && !message.content && !message.reasoning;
  const stats: string[] = [];
  if (message.usage?.tok_per_s) stats.push(`${message.usage.tok_per_s} tok/s`);
  if (message.usage?.completion_tokens) stats.push(`${message.usage.completion_tokens} tokens`);
  if (message.finishReason === "length") stats.push("hit max tokens");
  if (message.status === "stopped") stats.push("stopped");

  return (
    <article className="flex flex-col gap-3" aria-busy={streaming}>
      {message.reasoning && <Reasoning message={message} />}
      {waiting && (
        <div className="flex items-center gap-1 py-2" aria-label="Waiting for the model">
          <span className="typing-dot" />
          <span className="typing-dot [animation-delay:150ms]" />
          <span className="typing-dot [animation-delay:300ms]" />
        </div>
      )}
      {message.content && (
        <div className="reply">
          <Markdown streaming={streaming}>{message.content}</Markdown>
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
          {message.content && <CopyButton text={message.content} />}
          {isLast && (
            <button
              type="button"
              aria-label="Retry"
              title="Retry"
              onClick={onRetry}
              className="flex size-8 items-center justify-center rounded-lg hover:bg-surface hover:text-text"
            >
              <RetryIcon size={15} />
            </button>
          )}
          {stats.length > 0 && <span className="ml-1.5">{stats.join(" · ")}</span>}
        </div>
      )}
    </article>
  );
}
