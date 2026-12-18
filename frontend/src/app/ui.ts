import { create } from "zustand";
import { persist } from "zustand/middleware";

/**
 * App-level UI state: the route (`/`, `/chat/{id}`, `/settings`), the sidebar, and the one
 * confirm dialog that can be open at a time.
 */

export type View = "chat" | "settings";

export interface Route {
  view: View;
  /** The saved chat in the URL. Null on the new-chat screen (and for temporary chats). */
  chatId: string | null;
}

export function parseRoute(pathname: string): Route {
  if (pathname === "/settings" || pathname.startsWith("/settings/")) {
    return { view: "settings", chatId: null };
  }
  const m = /^\/chat\/([\w-]+)\/?$/.exec(pathname);
  return { view: "chat", chatId: m ? m[1]! : null };
}

export function routePath(route: Route): string {
  if (route.view === "settings") return "/settings";
  return route.chatId ? `/chat/${route.chatId}` : "/";
}

export interface ConfirmRequest {
  title: string;
  body: string;
  confirmLabel: string;
  danger?: boolean;
  /** Shows a "Don't ask again" checkbox; called with its value when confirmed. */
  dontAskAgain?: (checked: boolean) => void;
  onConfirm: () => void | Promise<void>;
}

interface UiState extends Route {
  sidebarOpen: boolean;
  /** Where "Back to chat" returns to from Settings. */
  lastChatId: string | null;
  confirm: ConfirmRequest | null;
  /** Bumped by every askConfirm, so the dialog starts fresh for each request. */
  confirmSeq: number;
  /** The keyboard shortcuts dialog (Ctrl+/). */
  shortcutsOpen: boolean;
  setShortcutsOpen: (open: boolean) => void;
  navigate: (route: Partial<Route>, opts?: { replace?: boolean }) => void;
  setView: (view: View) => void;
  toggleSidebar: () => void;
  askConfirm: (req: ConfirmRequest) => void;
  closeConfirm: () => void;
}

const initial: Route =
  typeof window === "undefined"
    ? { view: "chat", chatId: null }
    : parseRoute(window.location.pathname);

export const useUi = create<UiState>()(
  persist(
    (set, get) => ({
      ...initial,
      sidebarOpen: true,
      lastChatId: initial.chatId,
      confirm: null,
      confirmSeq: 0,
      shortcutsOpen: false,
      setShortcutsOpen: (shortcutsOpen) => set({ shortcutsOpen }),
      navigate(partial, opts) {
        const s = get();
        const route: Route = {
          view: partial.view ?? "chat",
          chatId: partial.chatId !== undefined ? partial.chatId : null,
        };
        const path = routePath(route);
        if (typeof window !== "undefined" && window.location.pathname !== path) {
          if (opts?.replace) window.history.replaceState(null, "", path);
          else window.history.pushState(null, "", path);
        }
        set({
          ...route,
          lastChatId: route.view === "chat" ? route.chatId : s.lastChatId,
        });
      },
      setView(view) {
        const s = get();
        if (view === "settings") s.navigate({ view: "settings" });
        else s.navigate({ view: "chat", chatId: s.lastChatId });
      },
      toggleSidebar: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),
      askConfirm: (confirm) => set((s) => ({ confirm, confirmSeq: s.confirmSeq + 1 })),
      closeConfirm: () => set({ confirm: null }),
    }),
    { name: "yudus.ui", partialize: (s) => ({ sidebarOpen: s.sidebarOpen }) },
  ),
);

if (typeof window !== "undefined") {
  window.addEventListener("popstate", () => {
    const route = parseRoute(window.location.pathname);
    useUi.setState((s) => ({
      ...route,
      lastChatId: route.view === "chat" ? route.chatId : s.lastChatId,
    }));
  });
}
