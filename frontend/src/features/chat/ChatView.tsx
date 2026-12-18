import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useUi } from "@/app/ui";
import { Menu, MenuItem, Modal, buttonPrimary, buttonSecondary } from "@/components/Dialog";
import {
  ArrowDownIcon,
  DashedBubbleIcon,
  DotsIcon,
  DownloadIcon,
  PencilIcon,
  SidebarIcon,
  SlidersIcon,
  TrashIcon,
} from "@/components/icons";
import { findModel, useModels, visibleModels } from "@/lib/models";
import { Composer } from "@/features/composer/Composer";
import { collectSources } from "@/lib/citations";
import {
  confirmDelete,
  exportMarkdown,
  goNewChat,
  renameChat,
  useSettings,
  useTools,
} from "./actions";
import { ChatSettingsPanel } from "./ChatSettings";
import { AssistantReply, UserBubble, type Branch } from "./Messages";
import { ModelPicker } from "./ModelPicker";
import { useChat, useSelection } from "./store";
import { childrenIndex, pathTo } from "./tree";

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
                void exportMarkdown(chat.id);
              }}
            >
              <DownloadIcon size={15} /> Export as Markdown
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
  const messages = useChat((s) => s.messages);
  const leafId = useChat((s) => s.leafId);
  const streaming = useChat((s) => s.streaming);
  const loading = useChat((s) => s.loading);
  const loadError = useChat((s) => s.loadError);
  const temporary = useChat((s) => s.temporary);
  const draftTools = useChat((s) => s.draft.tools);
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
  const onSend = (text: string) => {
    if (!selection || !current) return;
    atBottomRef.current = true;
    void send(text, selection);
  };

  // Ctrl+K: new chat. Ctrl+Shift+Backspace: delete the open chat.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && !e.shiftKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        goNewChat();
      } else if (mod && e.shiftKey && e.key === "Backspace") {
        const c = useChat.getState().chat;
        if (!c) return;
        e.preventDefault();
        if (c.temporary) goNewChat();
        else confirmDelete([c.id], c.title);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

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
      tools={composerTools}
      onToggleTools={toggleTools}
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
                  branch={branchFor(m.id, m.parentId)}
                  canRegenerate={ready && !streaming && !m.id.startsWith("tmp-")}
                  onRegenerate={() => {
                    if (!selection) return;
                    atBottomRef.current = true;
                    void regenerate(m.id, selection);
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
          <div className="pointer-events-auto">{composer}</div>
        </div>
      </>
    );
  }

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
