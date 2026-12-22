import { useEffect } from "react";
import { confirmDelete, goNewChat } from "@/features/chat/actions";
import { replyText } from "@/features/chat/derive";
import { selectPath, useChat } from "@/features/chat/store";
import { copyText } from "@/lib/clipboard";
import { zoomWindow } from "@/lib/desktop";
import { focusComposer } from "@/lib/focus";
import { usePreview } from "@/features/preview/store";
import { useUi } from "./ui";

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
export const MOD = isMac ? "⌘" : "Ctrl";

/** Every shortcut, as the dialog lists it. */
export const SHORTCUTS: { keys: string[]; label: string }[] = [
  { keys: [MOD, "K"], label: "New chat" },
  { keys: [MOD, "Shift", "K"], label: "New temporary chat" },
  { keys: [MOD, "Shift", "F"], label: "Search chats" },
  { keys: [MOD, "B"], label: "Show or hide the sidebar" },
  { keys: [MOD, ","], label: "Settings" },
  { keys: [MOD, "P"], label: "Open a file in the preview (a chat with a folder)" },
  { keys: ["Shift", "Esc"], label: "Focus the message box" },
  { keys: ["Enter"], label: "Send (Shift+Enter: new line)" },
  { keys: ["/"], label: "Pick a skill (message box empty)" },
  { keys: ["Esc"], label: "Stop the reply (in the message box)" },
  { keys: [MOD, "↑"], label: "Edit your last message (message box empty)" },
  { keys: [MOD, "Shift", "C"], label: "Copy the last reply" },
  { keys: [MOD, "Shift", "Backspace"], label: "Delete this chat" },
  { keys: [MOD, "+"], label: `Zoom in (${MOD}+-: out, ${MOD}+0: back to 100%)` },
  { keys: [MOD, "/"], label: "Keyboard shortcuts" },
];

function copyLastReply() {
  const path = selectPath(useChat.getState());
  const last = [...path].reverse().find((m) => m.role === "assistant" && m.status !== "streaming");
  const text = last ? replyText(last) : "";
  if (text) void copyText(text).catch(() => {});
}

/** Open the last message's editor, unless the key is needed where the cursor is. */
function editLastMessage(): boolean {
  const el = document.activeElement;
  if (el instanceof HTMLTextAreaElement && el.dataset.composer !== undefined) {
    if (el.value) return false;
  } else if (el?.matches("input, textarea, select, [contenteditable]")) {
    return false;
  }
  // The chat's, or the side chat's when the cursor is in its popup.
  const side = el?.closest("[data-side]") ?? null;
  const buttons = [
    ...document.querySelectorAll<HTMLButtonElement>("button[data-edit-message]"),
  ].filter((b) => b.closest("[data-side]") === side);
  const last = buttons[buttons.length - 1];
  if (!last || last.disabled) return false;
  last.click();
  return true;
}

function focusSearch() {
  const ui = useUi.getState();
  if (ui.view !== "chat") ui.setView("chat");
  if (!ui.sidebarOpen) ui.toggleSidebar();
  // After the sidebar has rendered.
  setTimeout(() => {
    const el = document.querySelector<HTMLInputElement>('input[aria-label="Search chats"]');
    el?.focus();
    el?.select();
  }, 0);
}

/** The zoom a key asks for with Ctrl held. "=" is the + key without Shift. */
const ZOOM_KEYS: Record<string, "in" | "out" | "reset"> = {
  "+": "in",
  "=": "in",
  "-": "out",
  _: "out",
  "0": "reset",
};

/** App-wide keyboard shortcuts. Typing in a field only triggers the ones with a modifier. */
export function useShortcuts() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;
      const mod = isMac ? e.metaKey : e.ctrlKey;
      const key = e.key.toLowerCase();
      const ui = useUi.getState();
      const modal = !!document.querySelector('[aria-modal="true"]');

      if (e.shiftKey && key === "escape" && !mod) {
        if (modal) return;
        e.preventDefault();
        if (ui.view !== "chat") ui.setView("chat");
        setTimeout(focusComposer, 0);
        return;
      }
      if (!mod || e.altKey) return;
      if (key === "/") {
        e.preventDefault();
        ui.setShortcutsOpen(!ui.shortcutsOpen);
        return;
      }
      const zoom = ZOOM_KEYS[key];
      if (zoom) {
        if (zoomWindow(zoom)) e.preventDefault();
        return;
      }
      if (modal) return;
      if (key === "k" && !e.shiftKey) {
        e.preventDefault();
        goNewChat();
      } else if (key === "k" && e.shiftKey) {
        e.preventDefault();
        goNewChat({ temporary: true });
      } else if (key === "b" && !e.shiftKey) {
        e.preventDefault();
        ui.toggleSidebar();
      } else if (key === "," && !e.shiftKey) {
        e.preventDefault();
        ui.setView(ui.view === "settings" ? "chat" : "settings");
      } else if (key === "p" && !e.shiftKey) {
        // Only where there's a folder: elsewhere the browser's own Ctrl+P (print) stays.
        const c = useChat.getState().chat;
        if (ui.view !== "chat" || !c?.work_dir || c.temporary) return;
        e.preventDefault();
        usePreview.getState().setPicker(c.id);
      } else if (key === "f" && e.shiftKey) {
        e.preventDefault();
        focusSearch();
      } else if (key === "arrowup" && !e.shiftKey) {
        if (editLastMessage()) e.preventDefault();
      } else if (key === "c" && e.shiftKey) {
        e.preventDefault();
        copyLastReply();
      } else if (key === "backspace" && e.shiftKey) {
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
}
