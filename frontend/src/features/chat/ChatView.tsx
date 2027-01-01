import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { MOD } from "@/app/shortcuts";
import { useUi } from "@/app/ui";
import { ZoomButton } from "@/app/ZoomButton";
import { Menu, MenuItem, Modal, buttonPrimary, buttonSecondary } from "@/components/Dialog";
import {
  ArrowDownIcon,
  ChatBubbleIcon,
  CodeIcon,
  DashedBubbleIcon,
  DotsIcon,
  DownloadIcon,
  EyeIcon,
  FolderIcon,
  GlobeIcon,
  PencilIcon,
  PinIcon,
  SidebarIcon,
  SlidersIcon,
  TrashIcon,
} from "@/components/icons";
import type { ContextParts } from "@/lib/api";
import { findModel, formatTokens, useModels, visibleModels } from "@/lib/models";
import {
  confirmDelete,
  exportMarkdown,
  openFolder,
  goNewChat,
  pinChat,
  renameChat,
  useSettings,
  useTools,
} from "./actions";
import { ChatSettingsPanel } from "./ChatSettings";
import { FolderChip } from "./WorkFolder";
import { NavRail } from "./NavRail";
import { PromptDialog } from "./PromptDialog";
import { ModelPicker } from "./ModelPicker";
import { SelectionMenu } from "./SideQuestion";
import { useChat, useSelection } from "./store";
import { FilePicker } from "@/features/preview/FilePicker";
import { SidePane } from "@/features/preview/PreviewPane";
import { FileLinkContext, usePreview } from "@/features/preview/store";
import { TaskPanel } from "./TaskList";
import { ChatComposer, Thread } from "./Thread";
import { pathTo } from "./tree";
import { useFollowScroll } from "./useFollowScroll";
import { CONTEXT_WARN, contextTip, contextUse, pageMade } from "./derive";
import { continueInNewChat, useContinue } from "./continue";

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
      className={`pointer-events-auto mx-auto mb-2 flex max-w-(--chat-width) items-center gap-3 rounded-xl border px-4 py-2 text-[12.5px] text-text-soft ${tone}`}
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

function ContextMeter({
  used,
  size,
  parts,
}: {
  used: number;
  size: number | null;
  parts: ContextParts | null;
}) {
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
      className="flex shrink-0 items-center gap-1.5 rounded-lg px-2 py-1 text-[12px] whitespace-nowrap text-text-muted tabular-nums"
      data-tip={contextTip(used, size, parts)}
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
      <span className={size ? "@max-[480px]:hidden" : ""}>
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
  const setPicker = usePreview((s) => s.setPicker);
  const { showBrowser, closeBrowser } = usePreview();
  const browserOpen = usePreview((s) => !!chat && s.browser === chat.id);
  const { data: tools } = useTools();
  const hasBrowser = tools?.some((t) => t.name === "browser_open" && t.available) ?? false;
  const [menu, setMenu] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [inspecting, setInspecting] = useState<string | null>(null);
  // Left the chat: coming back to it doesn't open the dialog again.
  if (inspecting && inspecting !== chat?.id) setInspecting(null);
  const keepState = useChat((s) => s.keepState);
  const [keepFailed, setKeepFailed] = useState<{ chatId: string; why: string } | null>(null);
  const keepErr = keepFailed && keepFailed.chatId === chat?.id ? keepFailed.why : null;

  const iconBtn =
    "flex size-9 items-center justify-center rounded-lg text-text-muted hover:bg-surface aria-[pressed=true]:bg-surface aria-[expanded=true]:bg-surface";

  return (
    <div className="ml-auto flex shrink-0 items-center gap-1.5">
      <ZoomButton />
      {chat && hasBrowser && (
        <button
          type="button"
          aria-label="Browser"
          aria-pressed={browserOpen}
          data-tip={`${browserOpen ? "Hide" : "Show"} the browser the model uses`}
          onClick={() => (browserOpen ? closeBrowser() : showBrowser(chat.id))}
          className={iconBtn}
        >
          <GlobeIcon size={17} />
        </button>
      )}
      {chat && !chat.temporary && (
        <button
          type="button"
          aria-label="Open a file in the preview"
          data-tip={`Open a file in the preview (${MOD}+P)`}
          onClick={() => setPicker(chat.id)}
          className={iconBtn}
        >
          <EyeIcon size={17} />
        </button>
      )}
      <FolderChip onSettings={() => !settingsOpen && onSettings()} isNew={!chat && !hasMessages} />
      {!chat && !hasMessages && (
        <button
          type="button"
          aria-label="Temporary chat"
          aria-pressed={temporary}
          onClick={() => setTemporary(!temporary)}
          data-tip="Temporary chats are never saved and don't appear in the sidebar"
          className="flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-border px-2.5 text-[12.5px] whitespace-nowrap text-text-muted hover:bg-surface aria-[pressed=true]:border-accent aria-[pressed=true]:text-accent"
        >
          <DashedBubbleIcon size={14} />
          <span className="@max-[640px]:hidden">Temporary chat</span>
        </button>
      )}
      {chat?.temporary && (
        <>
          <span
            aria-label="Temporary chat"
            className="flex items-center gap-1.5 text-[12.5px] whitespace-nowrap text-accent"
          >
            <DashedBubbleIcon size={14} />
            <span className="@max-[640px]:hidden">Temporary chat</span>
          </span>
          {keepErr && !keepState && (
            <span role="alert" className="text-[12.5px] whitespace-nowrap text-danger">
              Not saved
            </span>
          )}
          <button
            type="button"
            disabled={streaming || !!keepState}
            data-tip={keepErr ?? "Save this chat to the sidebar"}
            onClick={() => {
              const chatId = chat.id;
              setKeepFailed(null);
              keep().catch((e: unknown) =>
                setKeepFailed({ chatId, why: e instanceof Error ? e.message : String(e) }),
              );
            }}
            className="h-8 rounded-lg border border-border px-2.5 text-[12.5px] whitespace-nowrap text-text-soft hover:bg-surface disabled:opacity-50"
          >
            {keepState ? "Saving…" : "Keep this chat"}
          </button>
        </>
      )}
      <button
        type="button"
        aria-label="Chat settings"
        data-tip="Chat settings"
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
                void openFolder(chat.id);
              }}
            >
              <FolderIcon size={15} /> Open chat folder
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
              onClick={() => {
                setMenu(false);
                setInspecting(chat.id);
              }}
            >
              <CodeIcon size={15} /> Inspect prompt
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
        <span
          role="alert"
          className="max-w-[200px] truncate text-[12px] text-danger @max-[640px]:max-w-[70px]"
        >
          {keepErr}
        </span>
      )}
      {/* Over the whole page: inside the header, a size container, it could be kept to it. */}
      {renaming &&
        chat &&
        createPortal(
          <RenameDialog chatId={chat.id} title={chat.title} onClose={() => setRenaming(false)} />,
          document.body,
        )}
      {inspecting &&
        createPortal(
          <PromptDialog chatId={inspecting} onClose={() => setInspecting(null)} />,
          document.body,
        )}
    </div>
  );
}

export function ChatView() {
  useRouteSync();
  const chat = useChat((s) => s.chat);
  const place = useChat((s) => s.place);
  const messages = useChat((s) => s.messages);
  const leafId = useChat((s) => s.leafId);
  const loading = useChat((s) => s.loading);
  const loadError = useChat((s) => s.loadError);
  const temporary = useChat((s) => s.temporary);
  const selection = useSelection((s) => s.selection);
  const { data, isLoading } = useModels();
  useSettings(); // loaded early: leaving a temporary chat reads it
  const { sidebarOpen, toggleSidebar, setView } = useUi();
  const [settingsOpen, setSettingsOpen] = useState(false);

  const current = findModel(data, selection?.endpointId, selection?.modelId);
  const path = useMemo(() => pathTo(messages, leafId), [messages, leafId]);
  const isTemp = chat ? chat.temporary : temporary;
  // A saved chat has a folder, its own or a picked one: file names in it open in the preview.
  const folderChat = chat && !chat.temporary ? chat.id : null;
  const showFile = usePreview((s) => s.show);
  const folderNow = chat?.work_dir ?? "";
  const links = useMemo(
    () =>
      folderChat
        ? {
            open: (file: string, folder = folderNow) => showFile(folderChat, file, folder),
            current: folderNow,
            moved: null,
          }
        : null,
    [folderChat, folderNow, showFile],
  );

  // A web page a reply made opens by itself when the reply ends, not when an old chat is opened.
  // It leaves the browser alone if the user has that open, and a narrow window, which it would fill.
  const last = path.at(-1);
  const live = useRef<string | null>(null);
  useEffect(() => {
    if (last?.status === "streaming") {
      live.current = last.id;
    } else if (last && last.id === live.current) {
      live.current = null;
      const page = pageMade(last);
      const isHere = (last.folder ?? folderNow) === folderNow;
      if (
        page &&
        folderChat &&
        isHere &&
        window.innerWidth >= 1024 &&
        !usePreview.getState().browser
      ) {
        showFile(folderChat, page, folderNow);
      }
    }
  }, [last, folderChat, folderNow, showFile]);

  const empty = path.length === 0;
  const { scrollRef, onScroll, atBottom, jump, jumpTo, stick } = useFollowScroll(
    path,
    chat?.id ?? null,
  );

  const ready = !!(selection && current);
  const model = current?.model;
  const context = contextUse(path);
  const used = context?.used ?? null;

  const composer = (
    <ChatComposer
      key={place}
      selection={selection}
      loadingModels={isLoading}
      onAct={stick}
      temporary={isTemp}
      autoFocus
      placeholder={
        empty
          ? isTemp
            ? "Ask anything. This chat won't be saved."
            : "Ask anything"
          : current
            ? `Reply to ${current.model.id}…`
            : "Reply…"
      }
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
          <div className="mx-auto flex max-w-(--chat-width) flex-col gap-7">
            <Thread path={path} selection={ready ? selection : null} onAct={stick} />
          </div>
        </div>
        <NavRail key={place} path={path} scrollRef={scrollRef} jumpTo={jumpTo} />
        <SelectionMenu scrollRef={scrollRef} />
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
          <TaskPanel path={path} />
          <ContextBar used={used} size={model?.context_len ?? null} onNewChat={() => goNewChat()} />
          <div className="pointer-events-auto">{composer}</div>
        </div>
      </>
    );
  }

  return (
    <FileLinkContext.Provider value={links}>
      <main data-chat-pane className="relative flex min-w-0 flex-1 flex-col lg:min-w-[420px]">
        {/* A size container: what's in it gives way by the header's own width, which depends on
            the sidebar and the preview pane too. Raised, so the model list opens over the chat. */}
        <header className="@container relative z-20 flex h-14 shrink-0 items-center gap-2 px-4 shadow-[inset_0_-1px_0_var(--color-surface)]">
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
          {context && !empty && <ContextMeter {...context} size={model?.context_len ?? null} />}
          <HeaderActions
            onSettings={() => setSettingsOpen(!settingsOpen)}
            settingsOpen={settingsOpen}
          />
        </header>
        {settingsOpen && <ChatSettingsPanel onClose={() => setSettingsOpen(false)} />}
        {body}
      </main>
      <SidePane chatId={chat?.id ?? null} folderChat={folderChat} />
      <FilePicker chatId={folderChat} folder={folderNow} />
    </FileLinkContext.Provider>
  );
}
