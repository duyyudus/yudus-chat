/**
 * Side chats: a discussion about a passage of a chat ("side question"), or going on from one of its
 * replies, in a popup. Each is a chat of its own (a temporary one on the backend, where the model
 * also reads the main chat up to that message), so it has everything a chat has, and the main chat
 * doesn't change. A chat keeps its side chat until the popup is closed, the chat is deleted or the
 * app is reloaded.
 */

import { create } from "zustand";
import { useUi } from "@/app/ui";
import type { ChatMeta } from "@/lib/api";
import { createSideChat, useChat, type ChatStore, type Passage } from "./store";

export interface Side {
  passage: Passage;
  store: ChatStore;
  /** The main chat, as it was last open: its folder is the side chat's too. */
  main: ChatMeta | null;
  /** Different for every side chat. */
  seq: number;
}

interface SideState {
  /** By the main chat's id. */
  sides: Record<string, Side>;
  /** Start a side chat, in place of the one there is. One with no messages takes the passage. */
  open: (passage: Passage) => void;
  close: (chatId: string) => void;
}

/** Whether opening another one would lose a discussion. */
export const hasDiscussion = (side: Side | undefined) =>
  !!side && Object.keys(side.store.getState().messages).length > 0;

/** What the popup is called. */
export const sideName = ({ quote }: Passage) => (quote ? "Side question" : "Side chat");

/** Open a side chat, asking first if the chat's present one would be lost. */
export function startSide(passage: Passage, onStart?: () => void) {
  const start = () => {
    useSide.getState().open(passage);
    onStart?.();
  };
  const current = useSide.getState().sides[passage.chatId];
  if (!current || !hasDiscussion(current)) {
    start();
    return;
  }
  useUi.getState().askConfirm({
    title: `Replace the ${sideName(current.passage).toLowerCase()}?`,
    body: "This chat already has one open. Starting another discards that discussion.",
    confirmLabel: "Replace",
    danger: true,
    onConfirm: start,
  });
}

/** Between the popup and the edges of the chat. */
const MARGIN = 8;

/**
 * Where the popup goes in the chat's part of the window: at the place it was given if it fits
 * there, else moved, and made smaller only if it has to be. It can be resized up to the edges.
 */
export function placePopup(
  pane: { left: number; top: number; right: number; bottom: number },
  size: { width: number; height: number },
  at: { x: number; y: number },
) {
  const start = (from: number, to: number, length: number, wanted: number) =>
    Math.max(from + MARGIN, Math.min(wanted, to - MARGIN - length));
  const left = start(pane.left, pane.right, size.width, at.x);
  const top = start(pane.top, pane.bottom, size.height, at.y);
  return {
    left,
    top,
    maxWidth: pane.right - MARGIN - left,
    maxHeight: pane.bottom - MARGIN - top,
  };
}

const settingsOf = (main: ChatMeta | null) => ({
  system_prompt: main?.system_prompt ?? null,
  params: main?.params ?? {},
  tools: main?.tools ?? null,
  skills: main?.skills ?? null,
});

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/**
 * Until something is asked, a side chat's settings follow the main chat's, except those the user
 * changed in the popup. With others the server would read the whole conversation again.
 */
function follow(side: Side, main: ChatMeta) {
  const was = settingsOf(side.main);
  const now = settingsOf(main);
  const { chat, draft, update } = side.store.getState();
  if (chat || hasDiscussion(side)) return;
  const keys = Object.keys(now) as (keyof typeof now)[];
  const changed = keys.filter((k) => !same(was[k], now[k]) && same(draft[k], was[k]));
  if (changed.length) void update(Object.fromEntries(changed.map((k) => [k, now[k]])));
}

let seq = 0;

export const useSide = create<SideState>()((set, get) => ({
  sides: {},

  open(passage) {
    const { chatId } = passage;
    const current = get().sides[chatId];
    const unused = current && !hasDiscussion(current) ? current.store.getState() : null;
    // Made already if its first message was stopped: then what it is about can't change any more.
    if (current && unused && (!unused.chat || same(passage, current.passage))) {
      set((s) => ({ sides: { ...s.sides, [chatId]: { ...current, passage } } }));
      return;
    }
    get().close(chatId);
    const main = useChat.getState().chat;
    const own = main?.id === chatId ? main : null;
    const side: Side = {
      passage,
      seq: ++seq,
      main: own,
      // The main chat's settings, to start with, or those of the unused one it replaces.
      store: createSideChat(
        () => get().sides[chatId]?.passage ?? passage,
        settingsOf(unused?.chat ?? own),
      ),
    };
    if (unused) side.store.setState({ typed: { ...unused.typed, reading: [] } });
    set((s) => ({ sides: { ...s.sides, [chatId]: side } }));
  },

  close(chatId) {
    const side = get().sides[chatId];
    if (!side) return;
    const sides = { ...get().sides };
    delete sides[chatId];
    set({ sides });
    side.store.getState().newChat(); // stops its reply and deletes it on the backend
  },
}));

// A temporary chat is deleted when it's left, and its side chat with it.
useChat.subscribe((s, prev) => {
  if (prev.chat?.temporary && s.chat?.id !== prev.chat.id) useSide.getState().close(prev.chat.id);
  const main = s.chat;
  const side = main && useSide.getState().sides[main.id];
  if (!side || side.main === main) return;
  follow(side, main);
  useSide.setState(({ sides }) => ({ sides: { ...sides, [main.id]: { ...side, main } } }));
});

if (typeof window !== "undefined") {
  window.addEventListener("pagehide", () => {
    for (const { store } of Object.values(useSide.getState().sides)) {
      const id = store.getState().chat?.id;
      if (id) void fetch(`/api/chats/${id}`, { method: "DELETE", keepalive: true }).catch(() => {});
    }
  });
}
