import { create } from "zustand";
import { persist } from "zustand/middleware";

/**
 * Theme and reply font. Kept in this browser (localStorage), not on the backend: it is applied
 * before the first paint (see index.html), so there is no flash of the wrong theme.
 */

export type Theme = "dark" | "light" | "system";
export type ReplyFont = "serif" | "sans";

export const REPLY_SIZES = { min: 14, max: 20, default: 16.5 };
export const STORAGE_KEY = "yudus.appearance";

interface Appearance {
  theme: Theme;
  replyFont: ReplyFont;
  replySize: number;
  set: (patch: Partial<Pick<Appearance, "theme" | "replyFont" | "replySize">>) => void;
}

export const useAppearance = create<Appearance>()(
  persist(
    (set) => ({
      theme: "dark",
      replyFont: "serif",
      replySize: REPLY_SIZES.default,
      set: (patch) => set(patch),
    }),
    { name: STORAGE_KEY },
  ),
);

const systemDark = () =>
  typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: dark)").matches;

export function resolveTheme(theme: Theme): "dark" | "light" {
  if (theme === "system") return systemDark() ? "dark" : "light";
  return theme;
}

export function applyAppearance(a: Pick<Appearance, "theme" | "replyFont" | "replySize">) {
  const root = document.documentElement;
  const theme = resolveTheme(a.theme);
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  root.dataset.replyFont = a.replyFont;
  root.style.setProperty("--reply-size", `${a.replySize}px`);
}

if (typeof window !== "undefined") {
  applyAppearance(useAppearance.getState());
  useAppearance.subscribe(applyAppearance);
  window
    .matchMedia?.("(prefers-color-scheme: dark)")
    .addEventListener?.("change", () => applyAppearance(useAppearance.getState()));
}
