import { create } from "zustand";
import { persist } from "zustand/middleware";

/** App-level UI state: which screen is open, sidebar collapsed or not. */
export const useUi = create<{
  view: "chat" | "settings";
  sidebarOpen: boolean;
  setView: (view: "chat" | "settings") => void;
  toggleSidebar: () => void;
}>()(
  persist(
    (set) => ({
      view: "chat",
      sidebarOpen: true,
      setView: (view) => set({ view }),
      toggleSidebar: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),
    }),
    { name: "yudus.ui", partialize: (s) => ({ sidebarOpen: s.sidebarOpen }) },
  ),
);
