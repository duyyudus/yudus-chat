import { create } from "zustand";
import { persist } from "zustand/middleware";

/**
 * Color theme, light or dark, reply font and chat width. Kept in this browser (localStorage), not on the backend: it is applied
 * before the first paint (see index.html), so there is no flash of the wrong theme.
 */

/** The color theme. Each has dark and light colors in styles/index.css, so "system" works in all. */
export type Palette = "claude" | "ayu";
/** Which of the palette's two sets of colors. */
export type Theme = "dark" | "light" | "system";
export type ReplyFont = "serif" | "sans";

export const REPLY_SIZES = { min: 14, max: 20, default: 16.5 };
/** Width of the message column and the message box, in px. A narrower window still wins. */
export const CHAT_WIDTHS = { min: 600, max: 1600, default: 760 };
export const STORAGE_KEY = "yudus.appearance";

interface Look {
  palette: Palette;
  theme: Theme;
  replyFont: ReplyFont;
  replySize: number;
  chatWidth: number;
}

interface Appearance extends Look {
  set: (patch: Partial<Look>) => void;
}

export const useAppearance = create<Appearance>()(
  persist(
    (set) => ({
      palette: "ayu",
      theme: "dark",
      replyFont: "serif",
      replySize: REPLY_SIZES.default,
      chatWidth: CHAT_WIDTHS.default,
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

export function applyAppearance(a: Look) {
  const root = document.documentElement;
  const theme = resolveTheme(a.theme);
  root.dataset.palette = a.palette;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  root.dataset.replyFont = a.replyFont;
  root.style.setProperty("--reply-size", `${a.replySize}px`);
  root.style.setProperty("--chat-width", `${a.chatWidth}px`);
}

if (typeof window !== "undefined") {
  applyAppearance(useAppearance.getState());
  useAppearance.subscribe(applyAppearance);
  window
    .matchMedia?.("(prefers-color-scheme: dark)")
    .addEventListener?.("change", () => applyAppearance(useAppearance.getState()));
}
