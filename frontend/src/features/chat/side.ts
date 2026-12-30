/**
 * Side chats: a discussion about a passage of a chat ("side question"), or going on from one of its
 * replies, in a popup. Each is a chat of its own (a temporary one on the backend, where the model
 * also reads the main chat up to that message), so it has everything a chat has, and the main chat
 * doesn't change. A chat can have several. Each stays until its popup is closed, the chat is deleted or
 * the app is reloaded.
 */

import { create } from "zustand";
import type { SideCorner } from "@/app/appearance";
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
  /** Where its popup starts: each of a chat's has another place. */
  slot: number;
  /** The popup with the highest is in front. */
  front: number;
}

interface SideState {
  /** Of all chats, oldest first. */
  sides: Side[];
  /** Open another side chat; one about the same with nothing asked yet comes to the front. */
  open: (passage: Passage) => void;
  raise: (seq: number) => void;
  close: (seq: number) => void;
  /** Close all of a main chat's. */
  closeAll: (chatId: string) => void;
}

/**
 * How many a chat can have. A browser makes six connections to the app at most, and every reply
 * being written holds one: with the main chat's, this leaves one for Stop and everything else.
 * Those of other chats aren't counted, though they go on answering: a hidden one has to be
 * followed, as nothing else tells the user that it is done or waits for them.
 */
export const MAX_SIDES = 4;

export const sidesOf = (sides: Side[], chatId: string) =>
  sides.filter((s) => s.passage.chatId === chatId);

const hasDiscussion = (side: Side) => Object.keys(side.store.getState().messages).length > 0;

/** Whether closing it would lose something. */
const inUse = (side: Side) => {
  const { typed } = side.store.getState();
  return (
    hasDiscussion(side) || !!typed.text.trim() || typed.files.length + typed.reading.length > 0
  );
};

const isAbout = (side: Side, { chatId, messageId, quote }: Passage) =>
  side.passage.chatId === chatId &&
  side.passage.messageId === messageId &&
  side.passage.quote === quote;

/** What the popup is called. */
export const sideName = ({ quote }: Passage) => (quote ? "Side question" : "Side chat");

/** Open a side chat. If the chat has no room for another, one is closed: asks first if it is used. */
export function startSide(passage: Passage, onStart?: () => void) {
  const { sides, open, close } = useSide.getState();
  const own = sidesOf(sides, passage.chatId);
  const start = () => {
    open(passage);
    onStart?.();
  };
  if (own.length < MAX_SIDES || own.some((s) => isAbout(s, passage) && !hasDiscussion(s))) {
    start();
    return;
  }
  const unused = own.find((s) => !inUse(s));
  const goes = unused ?? own[0]!;
  const replace = () => {
    close(goes.seq);
    start();
  };
  if (unused) {
    replace();
    return;
  }
  useUi.getState().askConfirm({
    title: `Replace the oldest ${sideName(goes.passage).toLowerCase()}?`,
    body: `A chat can have ${MAX_SIDES} open. Starting another discards what is in the oldest.`,
    confirmLabel: "Replace",
    danger: true,
    onConfirm: replace,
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

/** How far down the first popup starts, below the chat's own title bar. */
const TOP = 68;
const SMALLEST = 320;

/**
 * Where a popup starts until it is moved: in a top corner, each further one lower and more to the
 * middle, so that a strip of every title bar shows. With little room the steps are smaller, then
 * the popups.
 */
export function startPopup(
  pane: { left: number; top: number; right: number; bottom: number },
  size: { width: number; height: number },
  slot: number,
  usual: { width: number; height: number },
  corner: SideCorner,
) {
  const room = pane.bottom - pane.top - TOP - MARGIN;
  const step = Math.max(24, Math.min(48, (room - usual.height) / (MAX_SIDES - 1)));
  const down = slot * step;
  const height = Math.max(SMALLEST, Math.min(size.height, room - down));
  const inward = 24 + slot * 36;
  const x = corner === "top-left" ? pane.left + inward : pane.right - usual.width - inward;
  const at = { x, y: pane.top + TOP + down };
  return placePopup(pane, { ...size, height }, at);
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
let front = 0;

export const useSide = create<SideState>()((set, get) => ({
  sides: [],

  open(passage) {
    const { sides } = get();
    const same = sides.find((s) => isAbout(s, passage) && !hasDiscussion(s));
    if (same) {
      // Another object, so that the popup takes the cursor again.
      const again = { ...same, passage: { ...passage }, front: ++front };
      set({ sides: sides.map((s) => (s === same ? again : s)) });
      return;
    }
    const main = useChat.getState().chat;
    const own = main?.id === passage.chatId ? main : null;
    const taken = new Set(sidesOf(sides, passage.chatId).map((s) => s.slot));
    let slot = 0;
    while (taken.has(slot)) slot++;
    const side: Side = {
      passage,
      seq: ++seq,
      slot,
      front: ++front,
      main: own,
      store: createSideChat(passage, settingsOf(own)), // the main chat's, to start with
    };
    set({ sides: [...sides, side] });
  },

  raise(seq) {
    const { sides } = get();
    const side = sides.find((s) => s.seq === seq);
    if (!side || side.front === front) return;
    const raised = { ...side, front: ++front };
    set({ sides: sides.map((s) => (s === side ? raised : s)) });
  },

  close(seq) {
    const side = get().sides.find((s) => s.seq === seq);
    if (!side) return;
    set({ sides: get().sides.filter((s) => s !== side) });
    side.store.getState().newChat(); // stops its reply and deletes it on the backend
  },

  closeAll(chatId) {
    for (const { seq } of sidesOf(get().sides, chatId)) get().close(seq);
  },
}));

// A temporary chat is deleted when it's left, and its side chats with it.
useChat.subscribe((s, prev) => {
  if (prev.chat?.temporary && s.chat?.id !== prev.chat.id) {
    useSide.getState().closeAll(prev.chat.id);
  }
  const main = s.chat;
  if (!main) return;
  const late = sidesOf(useSide.getState().sides, main.id).filter((side) => side.main !== main);
  if (!late.length) return;
  for (const side of late) follow(side, main);
  useSide.setState(({ sides }) => ({
    sides: sides.map((side) => (side.passage.chatId === main.id ? { ...side, main } : side)),
  }));
});

if (typeof window !== "undefined") {
  window.addEventListener("pagehide", () => {
    for (const { store } of useSide.getState().sides) {
      const id = store.getState().chat?.id;
      if (id) void fetch(`/api/chats/${id}`, { method: "DELETE", keepalive: true }).catch(() => {});
    }
  });
}
