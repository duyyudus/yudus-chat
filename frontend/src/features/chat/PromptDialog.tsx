import { memo, useEffect, useState, type ReactNode } from "react";
import { Modal, buttonSecondary } from "@/components/Dialog";
import { ChevronDownIcon } from "@/components/icons";
import { getPrompt, type SentPrompt } from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { formatTokens } from "@/lib/models";
import { promptText, promptTitles } from "./prompt";
import { useChat } from "./store";
import { pathTo } from "./tree";

const size = (n: number) => `~${formatTokens(n)} token${n === 1 ? "" : "s"}`;

/** Sections can be in sections, so what depends on `open` looks at its own one only. */
function Section({
  title,
  text,
  tokens,
  open,
  children,
}: {
  title: string;
  text: string;
  tokens?: number;
  open?: boolean;
  children?: ReactNode;
}) {
  return (
    <details open={open} className="rounded-lg border border-border bg-bg">
      <summary className="flex cursor-pointer list-none items-center gap-3 px-3 py-2 text-[13px] select-none [&::-webkit-details-marker]:hidden">
        <span className="shrink-0 font-medium text-text">{title}</span>
        <span className="min-w-0 flex-1 truncate text-text-muted [[open]>summary>&]:invisible">
          {text.slice(0, 200)}
        </span>
        {tokens !== undefined && (
          <span className="shrink-0 text-[12px] text-text-muted tabular-nums">{size(tokens)}</span>
        )}
        <ChevronDownIcon
          size={14}
          className="shrink-0 text-text-muted [[open]>summary>&]:rotate-180"
        />
      </summary>
      {children ?? (
        <pre className="border-t border-border px-3 py-2.5 font-mono text-[12.5px] leading-relaxed wrap-anywhere whitespace-pre-wrap text-text-soft">
          {text}
        </pre>
      )}
    </details>
  );
}

const Prompt = memo(function Prompt({ prompt }: { prompt: SentPrompt }) {
  const { messages, tools, ...settings } = prompt.request;
  const titles = promptTitles(messages);
  return (
    <>
      <Section title="Settings" text={JSON.stringify(settings, null, 2)} />
      {!!tools?.length && (
        <Section
          title={`Tools (${tools.length})`}
          text={tools.map((t) => t.function.name).join(", ")}
          tokens={prompt.tokens.tools.reduce((sum, n) => sum + n, 0)}
        >
          <div className="space-y-2 border-t border-border p-2.5">
            {tools.map((t, i) => (
              <Section
                key={t.function.name}
                title={t.function.name}
                text={`${t.function.description ?? ""}\n\n${JSON.stringify(t.function.parameters ?? {}, null, 2)}`.trim()}
                tokens={prompt.tokens.tools[i]}
              />
            ))}
          </div>
        </Section>
      )}
      {messages.map((m, i) => (
        <Section
          key={i}
          title={titles[i]!}
          text={promptText(m)}
          tokens={prompt.tokens.messages[i]}
          open={m.role === "system" || i === messages.length - 1}
        />
      ))}
    </>
  );
});

/** "Inspect prompt": the chat's latest request to the model, whole. */
export function PromptDialog({ chatId, onClose }: { chatId: string; onClose: () => void }) {
  const [prompt, setPrompt] = useState<SentPrompt | null>();
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(0); // counts, so that each time shows as long
  // Only its id: a reply being written changes with every word.
  const shownId = useChat(
    (s) => pathTo(s.messages, s.leafId).findLast((m) => m.role === "assistant")?.id,
  );

  useEffect(() => {
    let gone = false;
    getPrompt(chatId).then(
      (r) => !gone && setPrompt(r.prompt),
      (e: unknown) => !gone && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      gone = true;
    };
  }, [chatId]);

  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(0), 1500);
    return () => clearTimeout(t);
  }, [copied]);

  const copy = () =>
    copyText(JSON.stringify(prompt?.request, null, 2)).then(
      () => {
        setError(null);
        setCopied((n) => n + 1);
      },
      (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
    );

  return (
    <Modal onClose={onClose} labelledBy="prompt-title" width={860}>
      <div className="flex max-h-[calc(100dvh-5.5rem)] flex-col">
        <h2 id="prompt-title" className="text-[17px] font-semibold">
          Prompt
        </h2>
        {prompt && (
          <p className="mt-1 text-[13px] text-text-muted">
            The latest request in this chat, as sent to {prompt.request.model} on{" "}
            {new Date(prompt.sent_at).toLocaleString()}: {size(prompt.tokens.total)}.
            {shownId &&
              shownId !== prompt.message_id &&
              " It was for another reply than the last one shown here."}
          </p>
        )}
        {error && (
          <p role="alert" className="mt-3 text-[13px] text-danger">
            {error}
          </p>
        )}
        {prompt === undefined && !error && (
          <p className="mt-3 text-[13.5px] text-text-muted">Loading…</p>
        )}
        {prompt === null && (
          <p className="mt-3 text-[13.5px] leading-relaxed text-text-muted">
            No prompt is saved for this chat yet. It is saved from the next message on.
          </p>
        )}
        {prompt && (
          <div className="mt-4 min-h-0 flex-1 space-y-2 overflow-y-auto">
            <Prompt prompt={prompt} />
          </div>
        )}
        <div className="mt-5 flex justify-end gap-2">
          {prompt && (
            <button type="button" className={buttonSecondary} onClick={() => void copy()}>
              {copied ? "Copied" : "Copy as JSON"}
            </button>
          )}
          <button type="button" autoFocus className={buttonSecondary} onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </Modal>
  );
}
