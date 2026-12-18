import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useUi } from "@/app/ui";
import { ArrowDownIcon, SidebarIcon } from "@/components/icons";
import { findModel, useModels, visibleModels } from "@/lib/models";
import { Composer } from "@/features/composer/Composer";
import { AssistantReply, UserBubble } from "./Messages";
import { ModelPicker } from "./ModelPicker";
import { useChat, useSelection } from "./store";

const BOTTOM_SLACK = 80;

export function ChatView() {
  const { messages, streaming, send, retry, stop } = useChat();
  const selection = useSelection((s) => s.selection);
  const { data, isLoading } = useModels();
  const { sidebarOpen, toggleSidebar, setView } = useUi();

  const current = findModel(data, selection?.endpointId, selection?.modelId);
  const empty = messages.length === 0;

  // Follow the reply while the user is at the bottom; stop following once they scroll up.
  const scrollRef = useRef<HTMLDivElement>(null);
  const [atBottom, setAtBottom] = useState(true);
  const atBottomRef = useRef(true);
  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const v = el.scrollHeight - el.scrollTop - el.clientHeight < BOTTOM_SLACK;
    atBottomRef.current = v;
    setAtBottom(v);
  };
  const jump = useCallback((smooth: boolean) => {
    const el = scrollRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  }, []);
  useLayoutEffect(() => {
    if (atBottomRef.current) jump(false);
  }, [messages, jump]);

  const onSend = (text: string) => {
    if (!selection || !current) return;
    atBottomRef.current = true;
    send(text, selection);
  };

  // Ctrl+K: new chat (clears the conversation).
  const reset = useChat((s) => s.reset);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        reset();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [reset]);

  const disabledReason = isLoading ? undefined : !current ? "Choose a model first" : undefined;
  const composer = (
    <Composer
      key={empty ? "empty" : "chat"}
      placeholder={empty ? "Ask anything" : current ? `Reply to ${current.model.id}…` : "Reply…"}
      streaming={streaming}
      disabled={!current}
      disabledReason={disabledReason}
      onSend={onSend}
      onStop={stop}
      autoFocus
    />
  );

  const online = (data ?? []).filter((e) => e.status === "online");
  const modelCount = online.reduce((n, e) => n + visibleModels(e).length, 0);

  return (
    <main className="relative flex min-w-0 flex-1 flex-col">
      <header className="flex h-14 shrink-0 items-center gap-2 border-b border-surface px-4">
        {!sidebarOpen && (
          <button
            type="button"
            aria-label="Open sidebar"
            onClick={toggleSidebar}
            className="flex size-9 items-center justify-center rounded-lg text-text-muted hover:bg-surface"
          >
            <SidebarIcon size={18} />
          </button>
        )}
        <ModelPicker />
      </header>

      {empty ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-6 px-6 pb-[10vh]">
          <h1 className="font-serif text-[32px] text-text">What are we working on?</h1>
          {composer}
          <p className="text-xs text-text-faint">
            {isLoading
              ? "Detecting models…"
              : data && data.length > 0
                ? `${online.length} endpoint${online.length === 1 ? "" : "s"} online · ${modelCount} model${modelCount === 1 ? "" : "s"} detected · `
                : "No endpoints yet · "}
            {!isLoading && (
              <button
                type="button"
                onClick={() => setView("settings")}
                className="text-link hover:underline"
              >
                {data && data.length > 0 ? "Manage" : "Add one"}
              </button>
            )}
          </p>
        </div>
      ) : (
        <>
          <div
            ref={scrollRef}
            onScroll={onScroll}
            className="flex-1 overflow-y-auto px-6 pt-8 pb-48"
          >
            <div className="mx-auto flex max-w-[760px] flex-col gap-7">
              {messages.map((m, i) =>
                m.role === "user" ? (
                  <UserBubble key={m.id} message={m} />
                ) : (
                  <AssistantReply
                    key={m.id}
                    message={m}
                    isLast={i === messages.length - 1}
                    onRetry={() => selection && current && retry(selection)}
                  />
                ),
              )}
            </div>
          </div>
          <div className="pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-bg from-60% to-transparent px-6 pt-10 pb-4">
            {!atBottom && (
              <button
                type="button"
                onClick={() => jump(true)}
                className="pointer-events-auto absolute -top-2 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-border bg-surface px-3 py-1.5 text-xs text-text-soft shadow-lg hover:bg-surface-2"
              >
                <ArrowDownIcon size={13} /> Jump to latest
              </button>
            )}
            <div className="pointer-events-auto">{composer}</div>
          </div>
        </>
      )}
    </main>
  );
}
