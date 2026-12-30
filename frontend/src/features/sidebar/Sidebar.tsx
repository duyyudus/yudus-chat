import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { MOD } from "@/app/shortcuts";
import { useUi } from "@/app/ui";
import { Menu, MenuItem } from "@/components/Dialog";
import {
  CheckSquareIcon,
  DotsIcon,
  DownloadIcon,
  FolderIcon,
  GearIcon,
  KeyboardIcon,
  PencilIcon,
  PinIcon,
  PlusIcon,
  SearchIcon,
  SidebarIcon,
  TrashIcon,
  XIcon,
} from "@/components/icons";
import {
  confirmDelete,
  exportMarkdown,
  goNewChat,
  goToChat,
  openFolder,
  pinChat,
  renameChat,
} from "@/features/chat/actions";
import { useUnseen } from "@/features/chat/notify";
import { useChat } from "@/features/chat/store";
import { listChats, type ChatSummary } from "@/lib/api";
import { chatsKey } from "@/lib/queryClient";
import { groupChats } from "./groups";

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function Sidebar() {
  const { toggleSidebar, setView, view } = useUi();
  const openChatId = useChat((s) => s.chat?.id ?? null);
  const [search, setSearch] = useState("");
  const q = useDebounced(search.trim(), 200);
  const {
    data: chats,
    isLoading,
    error,
  } = useQuery({
    queryKey: [...chatsKey, q],
    queryFn: () => listChats(q),
    placeholderData: (prev) => prev,
  });

  const [selecting, setSelecting] = useState(false);
  const [pickedRaw, setPicked] = useState<Set<string>>(new Set());
  const anchor = useRef<string | null>(null);
  const list = useMemo(() => chats ?? [], [chats]);
  const groups = useMemo(() => groupChats(list), [list]);

  // Only picks that are still listed count (not deleted, not filtered out by a search).
  const picked = useMemo(
    () => new Set(list.filter((c) => pickedRaw.has(c.id)).map((c) => c.id)),
    [list, pickedRaw],
  );

  const exitSelect = () => {
    setSelecting(false);
    setPicked(new Set());
    anchor.current = null;
  };

  useEffect(() => {
    if (!selecting) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !useUi.getState().confirm) exitSelect();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selecting]);

  const toggle = (id: string, shift: boolean) => {
    setPicked((p) => {
      const next = new Set(p);
      if (shift && anchor.current) {
        const ids = list.map((c) => c.id);
        const a = ids.indexOf(anchor.current);
        const b = ids.indexOf(id);
        if (a >= 0 && b >= 0) {
          for (const x of ids.slice(Math.min(a, b), Math.max(a, b) + 1)) next.add(x);
          return next;
        }
      }
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    anchor.current = id;
  };

  const onRowClick = (chat: ChatSummary, e: React.MouseEvent) => {
    if (selecting) {
      toggle(chat.id, e.shiftKey);
    } else if (e.ctrlKey || e.metaKey) {
      setSelecting(true);
      setPicked(new Set([chat.id]));
      anchor.current = chat.id;
    } else {
      goToChat(chat.id);
    }
  };

  const allPicked = list.length > 0 && list.every((c) => picked.has(c.id));
  const n = picked.size;

  return (
    <nav aria-label="Chats" className="flex w-[264px] shrink-0 flex-col bg-sidebar px-3 pt-3 pb-3">
      <div className="flex h-11 items-center justify-between pr-0.5 pl-2">
        <span className="font-serif text-[19px] font-semibold">Yudus Chat</span>
        <button
          type="button"
          aria-label="Close sidebar"
          onClick={toggleSidebar}
          className="flex size-9 items-center justify-center rounded-lg text-text-muted hover:bg-surface"
        >
          <SidebarIcon size={18} />
        </button>
      </div>

      <button
        type="button"
        onClick={() => goNewChat()}
        className="mt-3 flex h-10 items-center gap-2.5 rounded-[10px] bg-surface px-3.5 text-[14.5px] hover:bg-surface-2"
      >
        <PlusIcon size={16} className="text-accent" />
        New chat
        <span className="ml-auto text-xs text-text-faint">{MOD} K</span>
      </button>

      <label className="mt-2.5 flex h-[38px] items-center gap-2 rounded-[10px] border border-surface px-3 text-text-faint focus-within:border-border">
        <SearchIcon size={15} />
        <input
          type="search"
          aria-label="Search chats"
          placeholder="Search chats"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") setSearch("");
          }}
          className="min-w-0 flex-1 bg-transparent text-[14px] text-text outline-none placeholder:text-text-faint [&::-webkit-search-cancel-button]:hidden"
        />
        {search && (
          <button
            type="button"
            aria-label="Clear search"
            onClick={() => setSearch("")}
            className="text-text-faint hover:text-text"
          >
            <XIcon size={14} />
          </button>
        )}
      </label>

      <div className="mt-4 flex h-7 items-center justify-between pr-1 pl-2">
        <span className="text-[12.5px] text-text-faint">{q ? "Results" : "Chats"}</span>
        {list.length > 0 && (
          <button
            type="button"
            onClick={() => (selecting ? exitSelect() : setSelecting(true))}
            className="flex items-center gap-1.5 rounded-md px-1.5 py-0.5 text-[12.5px] text-text-muted hover:bg-surface hover:text-text"
          >
            <CheckSquareIcon size={13} />
            {selecting ? "Done" : "Select"}
          </button>
        )}
      </div>

      <div className="-mx-1 mt-1 flex-1 overflow-y-auto px-1 pb-2">
        {isLoading && <p className="px-2 py-2 text-[13px] text-text-faint">Loading…</p>}
        {error && <p className="px-2 py-2 text-[13px] text-danger">{error.message}</p>}
        {chats && list.length === 0 && (
          <p className="px-2 py-2 text-[13px] text-text-faint">
            {q ? "No chats match." : "No chats yet."}
          </p>
        )}
        {groups.map((g) => (
          <section key={g.label} className="mb-2">
            <h3 className="px-2 pt-2 pb-1 text-[12px] text-text-faint">{g.label}</h3>
            {g.chats.map((c) => (
              <ChatRow
                key={c.id}
                chat={c}
                active={view === "chat" && c.id === openChatId}
                selecting={selecting}
                checked={picked.has(c.id)}
                onClick={(e) => onRowClick(c, e)}
              />
            ))}
          </section>
        ))}
      </div>

      {selecting ? (
        <div className="border-t border-surface pt-2.5">
          <div className="flex items-center justify-between px-1 text-[13px]">
            <span className="text-text-muted">{n} selected</span>
            <button
              type="button"
              onClick={() => setPicked(allPicked ? new Set() : new Set(list.map((c) => c.id)))}
              className="text-link hover:underline"
            >
              {allPicked ? "Clear" : "Select all"}
            </button>
          </div>
          <div className="mt-2.5 flex gap-2">
            <button
              type="button"
              onClick={exitSelect}
              className="h-9 flex-1 rounded-[10px] border border-border text-[13.5px] text-text-soft hover:bg-surface"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={n === 0}
              onClick={() => confirmDelete([...picked], undefined, exitSelect)}
              className="h-9 flex-1 rounded-[10px] bg-danger text-[13.5px] font-medium text-on-danger hover:brightness-110 disabled:bg-surface-2 disabled:text-text-faint"
            >
              {n > 0 ? `Delete ${n}` : "Delete"}
            </button>
          </div>
        </div>
      ) : (
        <div className="flex gap-1 border-t border-surface pt-2">
          <button
            type="button"
            onClick={() => setView(view === "settings" ? "chat" : "settings")}
            aria-current={view === "settings" ? "page" : undefined}
            className="flex h-9 flex-1 items-center gap-2.5 rounded-lg px-2 text-[14px] text-text-soft hover:bg-surface aria-[current=page]:bg-surface"
          >
            <GearIcon size={16} />
            Settings
          </button>
          <button
            type="button"
            aria-label="Keyboard shortcuts"
            data-tip={`Keyboard shortcuts (${MOD}+/)`}
            onClick={() => useUi.getState().setShortcutsOpen(true)}
            className="flex size-9 items-center justify-center rounded-lg text-text-faint hover:bg-surface hover:text-text"
          >
            <KeyboardIcon size={17} />
          </button>
        </div>
      )}
    </nav>
  );
}

/** A reply in a chat that isn't open: being written, waiting for the user, or ready. */
function ReplyDot({ chat, unseen }: { chat: ChatSummary; unseen: boolean }) {
  const [label, color] = chat.needs_approval
    ? ["Waiting for you", "bg-warn"]
    : chat.generating
      ? ["Writing a reply", "bg-text-faint animate-pulse"]
      : unseen
        ? ["New reply", "bg-accent"]
        : [];
  if (!label) return null;
  return (
    <span
      role="img"
      aria-label={label}
      data-tip={label}
      className={`ml-auto size-2 shrink-0 rounded-full ${color}`}
    />
  );
}

function ChatRow({
  chat,
  active,
  selecting,
  checked,
  onClick,
}: {
  chat: ChatSummary;
  active: boolean;
  selecting: boolean;
  checked: boolean;
  onClick: (e: React.MouseEvent) => void;
}) {
  const unseen = useUnseen((s) => s.ids.includes(chat.id));
  const [menu, setMenu] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState(chat.title);
  const [err, setErr] = useState(false);

  const showError = () => {
    setErr(true);
    setTimeout(() => setErr(false), 2000);
  };

  const save = async () => {
    setRenaming(false);
    if (name.trim() && name.trim() !== chat.title) {
      try {
        await renameChat(chat.id, name);
      } catch {
        showError();
      }
    }
  };

  if (renaming) {
    return (
      <input
        autoFocus
        aria-label="Chat name"
        value={name}
        maxLength={200}
        onChange={(e) => setName(e.target.value)}
        onFocus={(e) => e.target.select()}
        onBlur={() => void save()}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur();
          if (e.key === "Escape") {
            setName(chat.title);
            setRenaming(false);
          }
        }}
        className="h-[34px] w-full rounded-lg border border-border bg-bg px-2 text-[14px] text-text outline-none"
      />
    );
  }

  const highlighted = selecting ? checked : active;
  return (
    <div
      className={`group relative flex h-[34px] items-center rounded-lg ${
        highlighted ? "bg-surface-2" : "hover:bg-surface"
      }`}
    >
      <button
        type="button"
        onClick={onClick}
        aria-current={active ? "page" : undefined}
        aria-pressed={selecting ? checked : undefined}
        data-tip={chat.title}
        className="flex h-full min-w-0 flex-1 items-center gap-2.5 px-2 text-left text-[14px] text-text-soft"
      >
        {selecting && (
          <input
            type="checkbox"
            readOnly
            tabIndex={-1}
            checked={checked}
            aria-hidden="true"
            className="pointer-events-none size-4 shrink-0 accent-accent"
          />
        )}
        <span className={`truncate ${err ? "text-danger" : ""}`}>{chat.title || "Untitled"}</span>
        {!active && <ReplyDot chat={chat} unseen={unseen} />}
      </button>
      {!selecting && (
        <button
          type="button"
          aria-label={`Options for ${chat.title || "Untitled"}`}
          aria-haspopup="menu"
          aria-expanded={menu}
          onClick={() => setMenu(!menu)}
          className={`mr-1 flex size-7 shrink-0 items-center justify-center rounded-md text-text-muted hover:bg-surface-2 hover:text-text ${
            menu ? "flex" : "hidden group-focus-within:flex group-hover:flex"
          }`}
        >
          <DotsIcon size={16} />
        </button>
      )}
      <Menu open={menu} onClose={() => setMenu(false)} className="top-9 right-0">
        <MenuItem
          onClick={() => {
            setMenu(false);
            setName(chat.title);
            setRenaming(true);
          }}
        >
          <PencilIcon size={15} /> Rename
        </MenuItem>
        <MenuItem
          onClick={() => {
            setMenu(false);
            pinChat(chat.id, !chat.pinned).catch(showError);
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
  );
}
