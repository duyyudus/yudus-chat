/**
 * Side questions: a discussion about a passage of a chat, in a popup. Each is a chat of its own
 * (a temporary one on the backend, where the model also reads the main chat up to the passage),
 * so it has everything a chat has, and the main chat doesn't change. A chat keeps its side chat
 * until the popup is closed, the chat is deleted or the app is reloaded.
 */

import { create } from "zustand";
import { createSideChat, useChat, type ChatStore, type Passage } from "./store";

export interface Side {
  passage: Passage;
  store: ChatStore;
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

let seq = 0;

export const useSide = create<SideState>()((set, get) => ({
  sides: {},

  open(passage) {
    const { chatId } = passage;
    const current = get().sides[chatId];
    if (current && !hasDiscussion(current)) {
      set((s) => ({ sides: { ...s.sides, [chatId]: { ...current, passage } } }));
      return;
    }
    get().close(chatId);
    const main = useChat.getState().chat;
    const own = main?.id === chatId ? main : null;
    const side: Side = {
      passage,
      seq: ++seq,
      // The main chat's settings, to start with.
      store: createSideChat(() => get().sides[chatId]?.passage ?? passage, {
        system_prompt: own?.system_prompt ?? null,
        params: own?.params ?? {},
        tools: own?.tools ?? null,
        skills: own?.skills ?? null,
      }),
    };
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
});

if (typeof window !== "undefined") {
  window.addEventListener("pagehide", () => {
    for (const { store } of Object.values(useSide.getState().sides)) {
      const id = store.getState().chat?.id;
      if (id) void fetch(`/api/chats/${id}`, { method: "DELETE", keepalive: true }).catch(() => {});
    }
  });
}
