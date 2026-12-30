import { useEffect, useRef, useState } from "react";
import {
  BookIcon,
  BulbIcon,
  ChatBubbleIcon,
  CheckIcon,
  ChecklistIcon,
  ChevronDownIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  CopyIcon,
  ForkIcon,
  PageIcon,
  PencilIcon,
  PlainTextIcon,
  RetryIcon,
  UndoIcon,
} from "@/components/icons";
import { BlobImage } from "@/components/BlobImage";
import { Markdown } from "@/components/Markdown";
import { FileLinkContext, useLinksIn } from "@/features/preview/store";
import { attachmentUrl, type Compaction } from "@/lib/api";
import type { Sources } from "@/lib/citations";
import { copyText } from "@/lib/clipboard";
import { seconds } from "@/lib/duration";
import { formatBytes } from "@/lib/files";
import { focusComposer } from "@/lib/focus";
import { formatTokens } from "@/lib/models";
import { toPlainText } from "@/lib/plainText";
import { splitQuotes } from "@/lib/quote";
import { contextNotes, replyText, waitLabel } from "./derive";
import { continueInNewChat, useContinue } from "./continue";
import { useFork } from "./fork";
import { ModelList } from "./ModelList";
import {
  isPending,
  useChat,
  useChatStore,
  useThisChat,
  type Attached,
  type Msg,
  type Round,
  type ToolCall,
  type Selection,
} from "./store";
import { picturesOf, type CallPictures } from "./pictures";
import { TodoCard } from "./TaskList";
import { finished, inTaskList, replyTodos } from "./todos";
import { ToolCard, ToolGroup } from "./ToolCards";
import { Widget } from "./Widget";
import { widgetsOf } from "./widgetPage";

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

function CopyButton({
  text,
  label,
  title = "Copy",
  plain = false,
}: {
  text: string;
  label: string;
  title?: string;
  /** Copy without the Markdown marks. */
  plain?: boolean;
}) {
  const Icon = plain ? PlainTextIcon : CopyIcon;
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      aria-label={label}
      data-tip={title}
      onClick={() => {
        copyText(plain ? toPlainText(text) : text).then(
          () => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          },
          () => {},
        );
      }}
      className={iconBtn}
    >
      {copied ? <CheckIcon size={15} /> : <Icon size={15} />}
    </button>
  );
}

const picture = "block max-h-[220px] max-w-[280px] bg-surface object-contain";

/** Files on a user message: image thumbnails (click to open) and file chips. */
export function Attachments({
  items,
  align = "end",
}: {
  items: Attached[];
  align?: "end" | "start";
}) {
  const chatId = useThisChat((s) => s.chat?.id);
  if (items.length === 0) return null;
  const url = (a: Attached) =>
    chatId && !a.preview && !a.id.includes("-") ? attachmentUrl(chatId, a.id) : undefined;
  return (
    <div className={`flex max-w-[80%] flex-wrap gap-2 ${align === "end" ? "justify-end" : ""}`}>
      {items.map((a) =>
        a.mime.startsWith("image/") ? (
          <a
            key={a.id}
            href={url(a)}
            target="_blank"
            rel="noopener noreferrer"
            data-tip={a.name}
            className="block overflow-hidden rounded-xl border border-border"
          >
            {a.preview ? (
              <BlobImage blob={a.preview} alt={a.name} className={picture} />
            ) : (
              <img src={url(a)} alt={a.name} className={picture} />
            )}
          </a>
        ) : (
          <a
            key={a.id}
            href={url(a)}
            target="_blank"
            rel="noopener noreferrer"
            className="flex max-w-[260px] items-center gap-2 rounded-xl border border-border bg-card px-3 py-2 text-[13px] hover:bg-surface-2"
          >
            <PageIcon size={16} className="shrink-0 text-accent" />
            <span className="min-w-0">
              <span className="block truncate text-text">{a.name}</span>
              <span className="block text-[11.5px] text-text-faint">{formatBytes(a.size)}</span>
            </span>
          </a>
        ),
      )}
    </div>
  );
}

/** On a user message that picked a skill with `/name`: its text, as the model got it. */
function PickedSkill({ skill }: { skill: { name: string; text: string } }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex max-w-[80%] items-center gap-1.5 text-[12.5px] text-text-muted hover:text-text"
      >
        <BookIcon size={14} className="shrink-0 text-accent" />
        <span className="shrink-0">Skill</span>
        <span className="truncate font-mono text-[12px]">{skill.name}</span>
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`shrink-0 ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <pre className="max-h-[320px] max-w-[80%] overflow-auto rounded-xl border border-border bg-card px-3.5 py-2.5 font-mono text-[12px] leading-normal break-words whitespace-pre-wrap text-text-soft">
          {skill.text}
        </pre>
      )}
    </>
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
    const hasFiles = message.attachments.length > 0;
    const submit = () => {
      if (!text.trim() && !hasFiles) return;
      setEditing(false);
      // One that wasn't sent can be sent again as it is.
      const unsent = message.id.startsWith("tmp-");
      if (unsent || text.trim() !== message.content.trim()) onEdit(text);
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
              e.preventDefault();
              setEditing(false);
              focusComposer(e.currentTarget);
            }
          }}
          className="block w-full resize-none bg-transparent leading-[1.55] text-text outline-none"
        />
        {hasFiles && (
          <p className="text-[12px] text-text-faint">
            Sent again with {message.attachments.map((a) => a.name).join(", ")}.
          </p>
        )}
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
            disabled={(!text.trim() && !hasFiles) || !canEdit}
            className="h-8 rounded-lg bg-accent px-3 text-[13px] font-medium text-on-accent hover:brightness-110 disabled:opacity-40"
          >
            Send
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="group flex flex-col items-end gap-1">
      <Attachments items={message.attachments} />
      {message.skill && <PickedSkill skill={message.skill} />}
      {message.content && (
        <div className="user-bubble max-w-[80%] rounded-[18px] bg-surface px-4 py-3 leading-[1.55] break-words whitespace-pre-wrap">
          {splitQuotes(message.content).map((part, i) =>
            part.quote ? (
              <blockquote
                key={i}
                className="my-2 border-l-2 border-accent/60 pl-3 text-text-muted first:mt-0 last:mb-0"
              >
                {part.text}
              </blockquote>
            ) : (
              <div key={i}>{part.text}</div>
            ),
          )}
        </div>
      )}
      <div className="-mr-1 flex items-center gap-0.5 opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 has-[[data-branch]]:opacity-100">
        <CopyButton text={message.content} label="Copy message" />
        <button
          type="button"
          aria-label="Edit message"
          data-tip="Edit"
          data-edit-message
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

/** A round's text, then the calls up to the next text: adjacent rounds with nothing written between them share one run. */
interface Segment {
  round: Round;
  calls: ToolCall[];
}

function segmentsOf(rounds: Round[]): Segment[] {
  const out: Segment[] = [];
  for (const r of rounds) {
    const prev = out[out.length - 1];
    const calls = r.calls.filter((c) => !inTaskList(c));
    if (prev && !r.reasoning && !r.content.trim()) prev.calls = [...prev.calls, ...calls];
    else out.push({ round: r, calls });
  }
  return out;
}

function RoundView({
  segment,
  sources,
  pictures,
  widgets,
  replyId,
}: {
  replyId: string;
  segment: Segment;
  sources?: Sources;
  /** The calls whose widgets show. */
  widgets: ToolCall[];
  pictures: Map<string, CallPictures>;
}) {
  const { round, calls } = segment;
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
      {calls.length === 1 ? (
        <ToolCard call={calls[0]!} pictures={pictures.get(calls[0]!.id)} />
      ) : (
        calls.length > 1 && <ToolGroup calls={calls} pictures={pictures} />
      )}
      {calls
        .filter((c) => widgets.includes(c))
        .map((c) => (
          <Widget key={c.id} call={c} replyId={replyId} />
        ))}
    </>
  );
}

/** Under a context-full error: carry the chat on from a summary. */
function ContinueLink() {
  const chat = useThisChat((s) => s.chat);
  const main = useChatStore() === useChat;
  const busy = useContinue((s) => s.busy);
  if (!chat || !main) return null;
  return (
    <button
      type="button"
      disabled={!!busy}
      onClick={() => void continueInNewChat(chat)}
      className="mt-2 block text-link hover:underline disabled:opacity-50"
    >
      {busy === chat.id ? "Summarising…" : "Continue in a new chat from a summary"}
    </button>
  );
}

/** A line across the chat: from here on the model has a summary of the older messages. */
function Compacted({ compacted }: { compacted: Compaction }) {
  const [open, setOpen] = useState(false);
  const { summary, before, after } = compacted;
  return (
    <div className="flex flex-col gap-2">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        title="Older messages were summed up for the model, to make room. You still see all of them. Click for the summary."
        className="flex w-full items-center gap-3 py-1 text-[13px] text-text-muted hover:text-text"
      >
        <span className="h-px flex-1 bg-border" />
        <span className="flex items-center gap-1.5 tabular-nums">
          <ChecklistIcon size={14} className="shrink-0" />
          Compacted
          {before && after ? ` · ~${formatTokens(before)} → ~${formatTokens(after)} tokens` : ""}
          <ChevronDownIcon
            size={12}
            strokeWidth={2.4}
            className={`shrink-0 ${open ? "rotate-180" : ""}`}
          />
        </span>
        <span className="h-px flex-1 bg-border" />
      </button>
      {open && (
        <div className="reply border-l-2 border-border py-0.5 pl-3.5 text-[13.5px] text-text-muted">
          <Markdown>{summary}</Markdown>
        </div>
      )}
    </div>
  );
}

/** The dots before the first token (and between tool rounds), with the time waited so far. */
function WaitingForModel({ progress }: { progress?: number }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const id = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(id);
  }, []);
  const { label, hint } = waitLabel(seconds, progress);
  return (
    <div className="flex flex-col gap-1 py-2" aria-label="Waiting for the model">
      <div className="flex items-center gap-1">
        <span className="typing-dot" />
        <span className="typing-dot [animation-delay:150ms]" />
        <span className="typing-dot [animation-delay:300ms]" />
        {label && <span className="ml-2 text-xs text-text-faint tabular-nums">{label}</span>}
      </div>
      {label && progress !== undefined && (
        <div className="mt-1 h-1 w-[220px] overflow-hidden rounded-full bg-surface-2">
          <div
            className="h-full rounded-full bg-accent transition-[width]"
            style={{ width: `${progress * 100}%` }}
          />
        </div>
      )}
      {hint && (
        <p className="text-xs text-text-faint">
          Local servers can take a while to load a model or read a long prompt. Stop gives up.
        </p>
      )}
    </div>
  );
}

/** Write the reply again with a model picked from a list. */
function RegenerateWith({
  disabled,
  onPick,
}: {
  disabled: boolean;
  onPick: (s: Selection) => void;
}) {
  const [open, setOpen] = useState<"up" | "down" | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(null);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);
  return (
    // In a side chat's popup the list is as wide as the popup: placed by the row of buttons.
    <div
      className="relative in-data-side:static"
      ref={ref}
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !open) return;
        e.preventDefault();
        setOpen(null);
      }}
    >
      <button
        type="button"
        aria-label="Regenerate with another model"
        data-tip="Regenerate with another model"
        aria-haspopup="listbox"
        aria-expanded={!!open}
        disabled={disabled}
        onClick={(e) => {
          const { top } = e.currentTarget.getBoundingClientRect();
          const box = e.currentTarget.closest("[data-side]")?.getBoundingClientRect();
          const middle = box ? box.top + box.height / 2 : window.innerHeight / 2;
          setOpen(open ? null : top > middle ? "up" : "down");
        }}
        className="-ml-1.5 flex h-8 w-5 items-center justify-center rounded-lg text-text-faint hover:bg-surface hover:text-text disabled:pointer-events-none disabled:opacity-40"
      >
        <ChevronDownIcon size={12} />
      </button>
      {open && !disabled && (
        <div
          className={`absolute left-0 z-20 w-[340px] max-w-[calc(100vw-32px)] in-data-side:max-w-full rounded-xl border border-border bg-surface p-1.5 text-text shadow-[0_12px_32px_rgba(0,0,0,0.45)] ${
            open === "up" ? "bottom-9" : "top-9"
          }`}
        >
          <p className="px-2.5 pt-1 pb-2 text-[12px] text-text-faint">
            For this reply only. The chat keeps its model.
          </p>
          <ModelList
            selected={null}
            onPick={(s) => {
              setOpen(null);
              onPick(s);
            }}
            onClose={() => setOpen(null)}
          />
        </div>
      )}
    </div>
  );
}

/** Go on from this reply in a new chat. */
function ForkButton({ onFork }: { onFork: () => void }) {
  const busy = useFork((s) => s.busy);
  return (
    <button
      type="button"
      aria-label="Fork into a new chat"
      data-tip="Fork into a new chat"
      disabled={busy}
      onClick={onFork}
      className={iconBtn}
    >
      <ForkIcon size={15} />
    </button>
  );
}

function ForkFailed({ messageId }: { messageId: string }) {
  const failed = useFork((s) => s.failed);
  if (failed?.messageId !== messageId) return null;
  return (
    <p role="alert" className="text-[12.5px] text-danger">
      Couldn't fork the chat: {failed.why}
    </p>
  );
}

interface AssistantProps {
  message: Msg;
  branch: Branch;
  canRegenerate: boolean;
  onRegenerate: () => void;
  canRegenerateWith: boolean;
  /** Write it again with this model, for this reply only. */
  onRegenerateWith: (s: Selection) => void;
  /** Search results on the conversation so far, for `[n]` citations. */
  sources?: Sources;
  /** The model's context size, when known. */
  contextSize?: number | null;
  /** The reply changed files that can be put back. */
  canUndo?: boolean;
  onUndo?: () => void;
  /** Start a new chat with the history up to this reply; not given where that can't be done. */
  onFork?: () => void;
  /** Open a side chat that goes on from this reply; not given where that can't be done. */
  onSideChat?: () => void;
  /** Find out how the reply went on, if nobody knows. */
  onReconnect?: () => void;
}

export function AssistantReply(props: AssistantProps) {
  const links = useLinksIn(props.message.folder);
  return (
    <FileLinkContext.Provider value={links}>
      <ReplyBody {...props} />
    </FileLinkContext.Provider>
  );
}

function ReplyBody({
  message,
  branch,
  canRegenerate,
  onRegenerate,
  canRegenerateWith,
  onRegenerateWith,
  sources,
  contextSize,
  canUndo,
  onUndo,
  onFork,
  onSideChat,
  onReconnect,
}: AssistantProps) {
  const streaming = message.status === "streaming";
  const toolRunning = message.rounds.some((r) =>
    r.calls.some((c) => isPending(c) && !inTaskList(c)),
  );
  const waiting = streaming && !message.content && !message.reasoning && !toolRunning;
  const text = replyText(message);
  const usedTools = message.rounds.some((r) => r.calls.length > 0);
  const pictures = picturesOf(message);
  const widgets = widgetsOf(message.rounds.flatMap((r) => r.calls));
  // Until the work is done, the panel above the message box shows the list.
  const lists = replyTodos(message).filter((t) => !streaming || finished(t));
  const stats: string[] = [];
  if (message.usage?.tok_per_s) stats.push(`${message.usage.tok_per_s} tok/s`);
  if (message.durationMs != null) stats.push(seconds(message.durationMs));
  if (message.usage?.completion_tokens) stats.push(`${message.usage.completion_tokens} tokens`);
  stats.push(...contextNotes(message, contextSize));
  if (message.status === "stopped") stats.push("stopped");
  if (message.undone) stats.push("file changes undone");

  return (
    <article className="flex flex-col gap-3" aria-busy={streaming}>
      {message.compacted && <Compacted compacted={message.compacted} />}
      {segmentsOf(message.rounds).map((seg, i) => (
        <RoundView
          key={i}
          replyId={message.id}
          segment={seg}
          sources={sources}
          pictures={pictures}
          widgets={widgets}
        />
      ))}
      {message.reasoning && (
        <Reasoning
          text={message.reasoning}
          thinkMs={message.thinkMs}
          thinkStartedAt={message.thinkStartedAt}
          live={streaming}
        />
      )}
      {message.compacting && (
        <p role="status" className="thinking-shimmer py-1 text-[13px] text-text-muted">
          The conversation is getting too long: summing up the older part…
        </p>
      )}
      {waiting && !message.compacting && <WaitingForModel progress={message.promptProgress} />}
      {lists.map((todos, i) => (
        <TodoCard key={i} todos={todos} />
      ))}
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
          {message.error?.includes("no longer fits") && <ContinueLink />}
          {onReconnect && (
            <button
              type="button"
              onClick={onReconnect}
              className="ml-2 font-medium underline underline-offset-2"
            >
              Check again
            </button>
          )}
        </div>
      )}
      {!streaming && (
        <div className="relative -ml-1.5 flex items-center gap-0.5 text-xs text-text-faint">
          {text && (
            <>
              <CopyButton text={text} label="Copy reply" title="Copy as Markdown" />
              <CopyButton
                text={text}
                label="Copy reply as plain text"
                title="Copy as plain text"
                plain
              />
            </>
          )}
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
          <RegenerateWith disabled={!canRegenerateWith} onPick={onRegenerateWith} />
          {(text || usedTools) && onSideChat && (
            <button
              type="button"
              aria-label="Side chat"
              data-tip="Side chat from here"
              onClick={onSideChat}
              className={iconBtn}
            >
              <ChatBubbleIcon size={15} />
            </button>
          )}
          {onFork && <ForkButton onFork={onFork} />}
          {canUndo && (
            <button
              type="button"
              aria-label="Undo file changes"
              title="Undo file changes"
              onClick={onUndo}
              className={iconBtn}
            >
              <UndoIcon size={15} />
            </button>
          )}
          <BranchNav branch={branch} />
          {stats.length > 0 && <span className="ml-1.5">{stats.join(" · ")}</span>}
          {message.model && (
            <span className="ml-auto truncate pl-3 text-text-faint/80" data-tip="Model">
              {message.model}
            </span>
          )}
        </div>
      )}
      {onFork && <ForkFailed messageId={message.id} />}
    </article>
  );
}
