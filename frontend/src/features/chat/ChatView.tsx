import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useUi } from "@/app/ui";
import { Menu, MenuItem, Modal, buttonPrimary, buttonSecondary } from "@/components/Dialog";
import {
  ArrowDownIcon,
  ChatBubbleIcon,
  DashedBubbleIcon,
  DotsIcon,
  DownloadIcon,
  PencilIcon,
  PinIcon,
  SidebarIcon,
  SlidersIcon,
  TrashIcon,
} from "@/components/icons";
import type { ThinkMode } from "@/lib/api";
import type { PendingFile } from "@/lib/files";
import { findModel, formatTokens, useModels, visibleModels } from "@/lib/models";
import { Composer } from "@/features/composer/Composer";
import { collectSources } from "@/lib/citations";
import {
  confirmDelete,
  exportMarkdown,
  goNewChat,
  pinChat,
  renameChat,
  useSettings,
  useTools,
} from "./actions";
import { ChatSettingsPanel } from "./ChatSettings";
import { AssistantReply, UserBubble, type Branch } from "./Messages";
import { ModelPicker } from "./ModelPicker";
import { useChat, useSelection } from "./store";
import { childrenIndex, pathTo } from "./tree";
import { CONTEXT_WARN, contextUsed } from "./derive";
import { continueInNewChat, useContinue } from "./continue";

const BOTTOM_SLACK = 80;

/** Keep the open chat in step with the URL (sidebar clicks, back/forward, reloads). */
function useRouteSync() {
  const view = useUi((s) => s.view);
  const routeChatId = useUi((s) => s.chatId);
  useEffect(() => {
    if (view !== "chat") return;
    const st = useChat.getState();
    if (routeChatId) {
      if (st.chat?.id !== routeChatId) void st.open(routeChatId);
    } else if (st.chat && !st.chat.temporary) {
      st.newChat();
    } else if (!st.chat && st.loadError) {
      st.newChat();
    }
  }, [view, routeChatId]);
}

function RenameDialog({
  chatId,
  title,
  onClose,
}: {
  chatId: string;
  title: string;
  onClose: () => void;
}) {
  const [name, setName] = useState(title);
  const [err, setErr] = useState<string | null>(null);
  const submit = async () => {
    try {
      await renameChat(chatId, name);
      onClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <Modal onClose={onClose} labelledBy="rename-title">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <h2 id="rename-title" className="text-[17px] font-semibold">
          Rename chat
        </h2>
        <input
          autoFocus
          aria-label="Chat name"
          value={name}
          maxLength={200}
          onChange={(e) => setName(e.target.value)}
          onFocus={(e) => e.target.select()}
          className="mt-4 h-10 w-full rounded-lg border border-border bg-bg px-3 text-[14px] text-text outline-none focus:border-text-faint"
        />
        {err && <p className="mt-2 text-[13px] text-danger">{err}</p>}
        <div className="mt-5 flex justify-end gap-2">
          <button type="button" className={buttonSecondary} onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className={buttonPrimary} disabled={!name.trim()}>
            Save
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Above the composer: the chat is nearly full, or "Continue in a new chat" is under way. */
function ContextBar({
  used,
  size,
  onNewChat,
}: {
  used: number | null;
  size: number | null;
  onNewChat: () => void;
}) {
  const chat = useChat((s) => s.chat);
  const { busy, error, errorFor } = useContinue();
  const full = used !== null && !!size && used >= size * CONTEXT_WARN;
  const mine = (id: string | null) => !!chat && id === chat.id;
  if (!chat || (!full && !mine(busy) && !mine(errorFor))) return null;

  let text;
  if (mine(busy)) text = "Summarising this chat for a new one. This can take a minute…";
  else if (mine(errorFor)) text = error;
  else
    text = `This chat is nearly full: ${formatTokens(used!)} of ${formatTokens(size!)} tokens. Replies may fail or be cut short.`;
  const tone =
    mine(errorFor) && !mine(busy) ? "border-danger/40 bg-danger/10" : "border-warn/40 bg-warn/10";
  return (
    <div
      role="status"
      className={`pointer-events-auto mx-auto mb-2 flex max-w-[760px] items-center gap-3 rounded-xl border px-4 py-2 text-[12.5px] text-text-soft ${tone}`}
    >
      <span className="flex-1">{text}</span>
      {!mine(busy) && (
        <>
          <button
            type="button"
            onClick={() => void continueInNewChat(chat)}
            className="shrink-0 text-link hover:underline"
          >
            {mine(errorFor) ? "Try again" : "Continue in a new chat"}
          </button>
          <button type="button" onClick={onNewChat} className="shrink-0 text-link hover:underline">
            New chat
          </button>
        </>
      )}
    </div>
  );
}

function ContextMeter({ used, size }: { used: number; size: number | null }) {
  const frac = size ? Math.min(1, used / size) : 0;
  const color =
    frac > 0.9
      ? "var(--color-danger)"
      : frac > 0.7
        ? "var(--color-warn)"
        : "var(--color-text-muted)";
  const r = 7;
  const c = 2 * Math.PI * r;
  return (
    <div
      className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-[12px] text-text-muted tabular-nums"
      title={
        size
          ? `Context: ${used.toLocaleString()} of ${size.toLocaleString()} tokens (${Math.round(frac * 100)}%)`
          : `Context: ${used.toLocaleString()} tokens`
      }
      aria-label="Context used"
    >
      {size && (
        <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true" className="-rotate-90">
          <circle
            cx="9"
            cy="9"
            r={r}
            fill="none"
            stroke="var(--color-surface-2)"
            strokeWidth="2.4"
          />
          <circle
            cx="9"
            cy="9"
            r={r}
            fill="none"
            stroke={color}
            strokeWidth="2.4"
            strokeDasharray={`${Math.max(frac * c, frac > 0 ? 1.5 : 0)} ${c}`}
            strokeLinecap="round"
          />
        </svg>
      )}
      <span>
        {formatTokens(used)}
        {size ? ` / ${formatTokens(size)}` : ""}
      </span>
    </div>
  );
}

function HeaderActions({
  onSettings,
  settingsOpen,
}: {
  onSettings: () => void;
  settingsOpen: boolean;
}) {
  const chat = useChat((s) => s.chat);
  const temporary = useChat((s) => s.temporary);
  const hasMessages = useChat((s) => Object.keys(s.messages).length > 0);
  const streaming = useChat((s) => s.streaming);
  const continuing = useContinue((s) => s.busy);
  const setTemporary = useChat((s) => s.setTemporary);
  const keep = useChat((s) => s.keep);
  const [menu, setMenu] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [keepErr, setKeepErr] = useState<string | null>(null);

  const iconBtn =
    "flex size-9 items-center justify-center rounded-lg text-text-muted hover:bg-surface aria-[pressed=true]:bg-surface aria-[expanded=true]:bg-surface";

  return (
    <div className="ml-auto flex items-center gap-1.5">
      {!chat && !hasMessages && (
        <button
          type="button"
          aria-pressed={temporary}
          onClick={() => setTemporary(!temporary)}
          title="Temporary chats are never saved and don't appear in the sidebar"
          className="flex h-8 items-center gap-1.5 rounded-lg border border-border px-2.5 text-[12.5px] text-text-muted hover:bg-surface aria-[pressed=true]:border-accent aria-[pressed=true]:text-accent"
        >
          <DashedBubbleIcon size={14} />
          Temporary chat
        </button>
      )}
      {chat?.temporary && (
        <>
          <span className="flex items-center gap-1.5 text-[12.5px] text-accent">
            <DashedBubbleIcon size={14} /> Temporary chat
          </span>
          <button
            type="button"
            disabled={streaming}
            title={keepErr ?? "Save this chat to the sidebar"}
            onClick={() => {
              setKeepErr(null);
              keep().catch((e: unknown) => setKeepErr(e instanceof Error ? e.message : String(e)));
            }}
            className="h-8 rounded-lg border border-border px-2.5 text-[12.5px] text-text-soft hover:bg-surface disabled:opacity-50"
          >
            Keep this chat
          </button>
        </>
      )}
      <button
        type="button"
        aria-label="Chat settings"
        title="Chat settings"
        aria-pressed={settingsOpen}
        onClick={onSettings}
        className={iconBtn}
      >
        <SlidersIcon size={17} />
      </button>
      {chat && !chat.temporary && (
        <div className="relative">
          <button
            type="button"
            aria-label="Chat options"
            aria-haspopup="menu"
            aria-expanded={menu}
            onClick={() => setMenu(!menu)}
            className={iconBtn}
          >
            <DotsIcon size={17} />
          </button>
          <Menu open={menu} onClose={() => setMenu(false)} className="top-10 right-0">
            <MenuItem
              onClick={() => {
                setMenu(false);
                setRenaming(true);
              }}
            >
              <PencilIcon size={15} /> Rename
            </MenuItem>
            <MenuItem
              onClick={() => {
                setMenu(false);
                void pinChat(chat.id, !chat.pinned).catch(() => {});
              }}
            >
              <PinIcon size={15} /> {chat.pinned ? "Unpin" : "Pin"}
            </MenuItem>
            <MenuItem
              onClick={() => {
                setMenu(false);
                void exportMarkdown(chat.id);
              }}
            >
              <DownloadIcon size={15} /> Export as Markdown
            </MenuItem>
            <MenuItem
              disabled={streaming || !!continuing}
              onClick={() => {
                setMenu(false);
                void continueInNewChat(chat);
              }}
            >
              <ChatBubbleIcon size={15} /> Continue in a new chat
            </MenuItem>
            <MenuItem
              danger
              onClick={() => {
                setMenu(false);
                confirmDelete([chat.id], chat.title);
              }}
            >
              <TrashIcon size={15} /> Delete
            </MenuItem>
          </Menu>
        </div>
      )}
      {keepErr && (
        <span role="alert" className="max-w-[200px] truncate text-[12px] text-danger">
          {keepErr}
        </span>
      )}
      {renaming && chat && (
        <RenameDialog chatId={chat.id} title={chat.title} onClose={() => setRenaming(false)} />
      )}
    </div>
  );
}

export function ChatView() {
  useRouteSync();
  const chat = useChat((s) => s.chat);
  const prefill = useChat((s) => s.prefill);
  const messages = useChat((s) => s.messages);
  const leafId = useChat((s) => s.leafId);
  const streaming = useChat((s) => s.streaming);
  const loading = useChat((s) => s.loading);
  const loadError = useChat((s) => s.loadError);
  const temporary = useChat((s) => s.temporary);
  const draftTools = useChat((s) => s.draft.tools);
  const draftParams = useChat((s) => s.draft.params);
  const { send, edit, regenerate, switchBranch, stop, update } = useChat.getState();
  const { data: toolList } = useTools();
  const selection = useSelection((s) => s.selection);
  const { data, isLoading } = useModels();
  useSettings(); // loaded early: leaving a temporary chat reads it
  const { sidebarOpen, toggleSidebar, setView } = useUi();
  const [settingsOpen, setSettingsOpen] = useState(false);

  const current = findModel(data, selection?.endpointId, selection?.modelId);
  const path = useMemo(() => pathTo(messages, leafId), [messages, leafId]);
  const kids = useMemo(() => childrenIndex(messages), [messages]);
  const sources = useMemo(
    () => collectSources(path.flatMap((m) => (m.role === "assistant" ? m.rounds : []))),
    [path],
  );

  // Tools for this chat: available app-wide, then this chat's switches over each default.
  const switches = (chat ? chat.tools : draftTools) ?? {};
  const composerTools = (toolList ?? [])
    .filter((t) => t.available)
    .map((t) => ({
      name: t.name,
      title: t.title,
      description: t.description,
      on: switches[t.name] ?? t.default_on,
      asks: t.needs_approval && !(chat?.allow_tools ?? []).includes(t.name),
      server: t.server,
    }));
  const toggleTools = (changes: Record<string, boolean>) =>
    void update({ tools: { ...switches, ...changes } }).catch(() => {});
  const isTemp = chat ? chat.temporary : temporary;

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
  }, [path, jump]);
  // Content also grows on its own (code highlighting, tool cards opening): keep following.
  const empty = path.length === 0;
  useEffect(() => {
    const inner = scrollRef.current?.firstElementChild;
    if (!inner || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      if (atBottomRef.current) jump(false);
    });
    ro.observe(inner);
    return () => ro.disconnect();
  }, [empty, chat?.id, jump]);
  // A newly opened chat starts at the bottom.
  const chatId = chat?.id ?? null;
  const [shownChat, setShownChat] = useState(chatId);
  if (shownChat !== chatId) {
    setShownChat(chatId);
    setAtBottom(true);
  }
  useLayoutEffect(() => {
    atBottomRef.current = true;
    jump(false);
  }, [chatId, jump]);

  const ready = !!(selection && current);
  const onSend = (text: string, files: PendingFile[]) => {
    if (!selection || !current) return;
    atBottomRef.current = true;
    void send(text, selection, files);
  };

  const params = (chat ? chat.params : draftParams) ?? {};
  const think: ThinkMode = params.think ?? "auto";
  const setThink = (mode: ThinkMode) => {
    const next = { ...params };
    if (mode === "auto") delete next.think;
    else next.think = mode;
    void update({ params: next }).catch(() => {});
  };
  const model = current?.model;
  const used = contextUsed(path);

  const branchFor = (id: string, parentId: string | null): Branch => {
    const list = kids.get(parentId ?? "") ?? [];
    return {
      index: list.findIndex((m) => m.id === id),
      count: list.length,
      onPrev: () => switchBranch(id, -1),
      onNext: () => switchBranch(id, 1),
      disabled: streaming,
    };
  };

  const disabledReason = isLoading ? undefined : !current ? "Choose a model first" : undefined;
  const composer = (
    <Composer
      key={chat?.id ?? (isTemp ? "temp" : "new")}
      placeholder={
        empty
          ? isTemp
            ? "Ask anything. This chat won't be saved."
            : "Ask anything"
          : current
            ? `Reply to ${current.model.id}…`
            : "Reply…"
      }
      streaming={streaming}
      temporary={isTemp}
      disabled={!ready}
      disabledReason={disabledReason}
      onSend={onSend}
      onStop={stop}
      autoFocus
      initialText={prefill}
      tools={composerTools}
      onToggleTools={toggleTools}
      toolsOffReason={
        model?.tools === false
          ? "This model is marked as not handling tools (Settings › Models)"
          : undefined
      }
      vision={model?.vision ?? null}
      think={think}
      onThink={model && model.reasoning !== false ? setThink : undefined}
    />
  );

  const online = (data ?? []).filter((e) => e.status === "online");
  const modelCount = online.reduce((n, e) => n + visibleModels(e).length, 0);

  let body;
  if (loading) {
    body = (
      <div className="flex flex-1 items-center justify-center text-sm text-text-faint">
        Loading…
      </div>
    );
  } else if (loadError) {
    body = (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 pb-[10vh] text-sm text-text-muted">
        <p>{loadError === "Chat not found" ? "This chat doesn't exist anymore." : loadError}</p>
        <button type="button" onClick={() => goNewChat()} className="text-link hover:underline">
          Start a new chat
        </button>
      </div>
    );
  } else if (empty) {
    body = (
      <div className="flex flex-1 flex-col items-center justify-center gap-6 px-6 pb-[10vh]">
        <h1 className="font-serif text-[32px] text-text">
          {isTemp ? "Temporary chat" : "What are we working on?"}
        </h1>
        {isTemp && (
          <p className="-mt-3 max-w-[460px] text-center text-[13.5px] text-text-muted">
            Not saved and not in your history. It's deleted when you leave it or close the app.
          </p>
        )}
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
    );
  } else {
    body = (
      <>
        <div ref={scrollRef} onScroll={onScroll} className="flex-1 overflow-y-auto px-6 pt-8 pb-48">
          <div className="mx-auto flex max-w-[760px] flex-col gap-7">
            {path.map((m) =>
              m.role === "user" ? (
                <UserBubble
                  key={m.id}
                  message={m}
                  branch={branchFor(m.id, m.parentId)}
                  canEdit={ready && !streaming}
                  onEdit={(text) => {
                    if (!selection) return;
                    atBottomRef.current = true;
                    void edit(m.id, text, selection);
                  }}
                />
              ) : (
                <AssistantReply
                  key={m.id}
                  message={m}
                  sources={sources}
                  contextSize={model?.context_len ?? null}
                  branch={branchFor(m.id, m.parentId)}
                  canRegenerate={ready && !streaming && !m.id.startsWith("tmp-")}
                  onRegenerate={() => {
                    if (!selection) return;
                    atBottomRef.current = true;
                    void regenerate(m.id, selection);
                  }}
                  canRegenerateWith={!streaming && !m.id.startsWith("tmp-")}
                  onRegenerateWith={(other) => {
                    atBottomRef.current = true;
                    void regenerate(m.id, other, true);
                  }}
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
          <ContextBar used={used} size={model?.context_len ?? null} onNewChat={() => goNewChat()} />
          <div className="pointer-events-auto">{composer}</div>
        </div>
      </>
    );
  }

  return (
    <main className="relative flex min-w-0 flex-1 flex-col">
      <header className="flex h-14 shrink-0 items-center gap-2 px-4 shadow-[inset_0_-1px_0_var(--color-surface)]">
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
        {used !== null && !empty && <ContextMeter used={used} size={model?.context_len ?? null} />}
        <HeaderActions
          onSettings={() => setSettingsOpen(!settingsOpen)}
          settingsOpen={settingsOpen}
        />
      </header>
      {settingsOpen && <ChatSettingsPanel onClose={() => setSettingsOpen(false)} />}
      {body}
    </main>
  );
}
