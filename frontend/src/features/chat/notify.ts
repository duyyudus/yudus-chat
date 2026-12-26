/**
 * Telling the user that a reply finished, or waits for Run / Skip, while they look elsewhere:
 * a dot in the sidebar for other chats; the tab title (or the taskbar button, in the desktop
 * window) and, if turned on, a system notification when the window isn't in front.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { listChats, type ChatSummary } from "@/lib/api";
import { flashTaskbar } from "@/lib/desktop";
import { chatsKey, refreshChatList } from "@/lib/queryClient";
import { goToChat } from "./actions";
import { sideName, useSide, type Side } from "./side";
import { useChat, type ChatState, type ChatStore } from "./store";

/** Off until turned on, per browser: it needs the browser's permission. */
export const useNotify = create<{ enabled: boolean; set: (enabled: boolean) => void }>()(
  persist((set) => ({ enabled: false, set: (enabled) => set({ enabled }) }), {
    name: "yudus.notify",
  }),
);

/** Other chats whose reply finished since they were last open. */
export const useUnseen = create<{ ids: string[] }>()(() => ({ ids: [] }));

/** Per chat, the messages that were finished when the user last left it. The chat list may still
 * say that one of them is being written: that it no longer is, then, is no news. */
const seenOver = new Map<string, ReadonlySet<string>>();

export type NewsKind = "finished" | "failed" | "approval";
interface News {
  kind: NewsKind;
  chatId: string;
  title: string;
  /** The side chat it is from. */
  side?: { seq: number; id?: string };
}

const TEXT: Record<NewsKind, string> = {
  finished: "Reply ready",
  failed: "The reply failed",
  approval: "Waiting for you",
};

const away = () => document.hidden || !document.hasFocus();

let pageTitle: string | null = null;

function announce({ kind, chatId, title, side }: News) {
  flashTaskbar(); // the desktop window checks for itself whether it is in front
  if (!away()) return;
  pageTitle ??= document.title;
  document.title = `● ${TEXT[kind]} – ${pageTitle}`;
  if (!useNotify.getState().enabled || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;
  try {
    // The tag keeps two open tabs from showing the same notification twice. A side chat is in one
    // tab only and has its own; it has no id if it couldn't be made.
    const tag = `yudus-${side ? (side.id ?? `${chatId}-side-${side.seq}`) : chatId}`;
    const n = new Notification(TEXT[kind], { body: title || "Untitled", tag });
    n.onclick = () => {
      window.focus();
      n.close();
      if (side) useSide.getState().raise(side.seq);
      goToChat(chatId); // also from the settings
    };
  } catch {
    // Some mobile browsers only allow notifications from service workers.
  }
}

/** Turn notifications on. Returns why not, or null when they are on. */
export async function enableNotifications(): Promise<string | null> {
  if (!("Notification" in window) || !window.isSecureContext) {
    return "Notifications aren't available here. Open the app at 127.0.0.1 on this computer.";
  }
  if ((await Notification.requestPermission()) !== "granted") {
    return "Notifications are blocked for this page. Allow them in the browser's site settings.";
  }
  useNotify.getState().set(true);
  return null;
}

/** What changed in chats other than the open one, between two versions of the chat list. `over`:
 * the replies the user saw the end of, per chat. */
export function listNews(
  prev: ChatSummary[],
  next: ChatSummary[],
  openId: string | null | undefined,
  over: ReadonlyMap<string, ReadonlySet<string>> = new Map(),
): News[] {
  const before = new Map(prev.map((c) => [c.id, c]));
  const news: News[] = [];
  for (const c of next) {
    const old = before.get(c.id);
    if (!old || c.id === openId) continue;
    if (old.generating && !c.generating) {
      if (old.generating_id && over.get(c.id)?.has(old.generating_id)) continue;
      news.push({ kind: "finished", chatId: c.id, title: c.title });
    } else if (c.needs_approval && !old.needs_approval) {
      news.push({ kind: "approval", chatId: c.id, title: c.title });
    }
  }
  return news;
}

/** Follow replies still being written in chats that aren't open. */
export function useChatListNews() {
  const openId = useChat((s) => s.chat?.id);
  const { data } = useQuery({
    queryKey: [...chatsKey, ""],
    queryFn: () => listChats(""),
    refetchInterval: (q) =>
      q.state.data?.some((c) => c.generating && c.id !== openId) ? 2000 : false,
    refetchIntervalInBackground: true,
  });
  const last = useRef<ChatSummary[]>([]);
  useEffect(() => {
    if (!data || data === last.current) return;
    const news = listNews(last.current, data, openId, seenOver);
    last.current = data;
    for (const n of news) announce(n);
    const done = news.filter((n) => n.kind === "finished").map((n) => n.chatId);
    if (done.length) {
      useUnseen.setState((s) => ({ ids: [...new Set([...s.ids, ...done])] }));
      void refreshChatList(); // a search in the sidebar shows another list
    }
  }, [data, openId]);
}

/** Say when a chat's reply finishes or waits for the user. `chatId`, `title`: what to open. */
function announceReply(
  s: ChatState,
  prev: ChatState,
  chatId: string,
  title: string,
  sideSeq?: number,
) {
  const reply = s.leafId ? s.messages[s.leafId] : undefined;
  const before = s.leafId ? prev.messages[s.leafId] : undefined;
  if (!reply || reply === before || before?.status !== "streaming") return;
  const asks = (m: typeof reply) =>
    m.rounds.some((r) => r.calls.some((c) => c.status === "needs_approval"));
  const side = sideSeq === undefined ? undefined : { seq: sideSeq, id: s.chat?.id };
  const tell = (kind: NewsKind) => announce({ kind, chatId, title, side });
  if (reply.status === "done") tell("finished");
  else if (reply.status === "error") tell("failed");
  else if (reply.status === "streaming" && asks(reply) && !asks(before)) tell("approval");
}

/** Follow the open chat and the side chats, and take the marks away once the user looks.
 * Returns how to stop. */
export function watchOpenChat(): () => void {
  const stopStores = new Map<ChatStore, () => void>();
  const stopChat = useChat.subscribe((s, prev) => {
    const chat = s.chat;
    if (prev.chat && prev.chat.id !== chat?.id) {
      const over = Object.values(prev.messages).filter((m) => m.status !== "streaming");
      seenOver.set(prev.chat.id, new Set(over.map((m) => m.id)));
    }
    if (!chat) return;
    if (chat.id !== prev.chat?.id) {
      useUnseen.setState((u) =>
        u.ids.includes(chat.id) ? { ids: u.ids.filter((id) => id !== chat.id) } : u,
      );
      return;
    }
    announceReply(s, prev, chat.id, chat.title);
  });
  const followSides = ({ sides }: { sides: Side[] }) => {
    const now = new Set(sides.map((side) => side.store));
    for (const [store, stop] of stopStores) {
      if (now.has(store)) continue;
      stop();
      stopStores.delete(store);
    }
    for (const { store, passage, seq } of sides) {
      if (stopStores.has(store)) continue;
      const stop = store.subscribe((s, before) =>
        announceReply(s, before, passage.chatId, sideName(passage), seq),
      );
      stopStores.set(store, stop);
    }
  };
  followSides(useSide.getState());
  const stopSides = useSide.subscribe(followSides);
  const seen = () => {
    if (pageTitle === null || away()) return;
    document.title = pageTitle;
    pageTitle = null;
  };
  window.addEventListener("focus", seen);
  document.addEventListener("visibilitychange", seen);
  return () => {
    stopChat();
    stopSides();
    for (const stop of stopStores.values()) stop();
    window.removeEventListener("focus", seen);
    document.removeEventListener("visibilitychange", seen);
  };
}
