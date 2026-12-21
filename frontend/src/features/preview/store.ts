import { createContext, useContext } from "react";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { apiGet } from "@/lib/api";

/** The preview pane: which file of which chat's folder it shows, and how wide it is. */

export type PreviewKind = "html" | "image" | "markdown" | "text" | "other";

export interface PreviewInfo {
  /** Relative to the chat's folder; a folder's `index.html` when a folder was asked for. */
  path: string;
  /** Where the file is served: `/preview/{chat}/{key}/{path}`, sandboxed. */
  url: string;
  kind: PreviewKind;
  size: number;
  /** Nanoseconds; for an HTML page, the newest file beside it (its CSS and scripts). */
  mtime: number;
}

export const getPreview = (chatId: string, path: string) =>
  apiGet<PreviewInfo>(`/chats/${chatId}/preview?path=${encodeURIComponent(path)}`);

export const PANE_WIDTH = { min: 320, default: 560 };

interface PreviewState {
  target: { chatId: string; path: string } | null;
  width: number;
  show: (chatId: string, path: string) => void;
  close: () => void;
  setWidth: (width: number) => void;
}

export const usePreview = create<PreviewState>()(
  persist(
    (set) => ({
      target: null,
      width: PANE_WIDTH.default,
      show: (chatId, path) => set({ target: { chatId, path } }),
      close: () => set({ target: null }),
      setWidth: (width) => set({ width: Math.max(PANE_WIDTH.min, Math.round(width)) }),
    }),
    { name: "yudus.preview", partialize: (s) => ({ width: s.width }) },
  ),
);

/** Opens a file of this chat's folder in the pane; null where there's no folder. */
export const FileLinkContext = createContext<((path: string) => void) | null>(null);
export const useFileLink = () => useContext(FileLinkContext);

// Extensions worth a link: what the pane shows well.
const SHOWN =
  /\.(html?|md|markdown|txt|png|jpe?g|gif|webp|avif|svg|ico|bmp|css|js|mjs|ts|tsx|jsx|json|py|csv|toml|ya?ml|ini|cfg|xml|sh|ps1|bat|sql|rs|go|java|c|h|cpp|hpp|cs|rb|php|lua|r|log)$/i;

/** Whether inline code in a reply (`site/index.html`) reads as a file to open. */
export function looksLikeFile(text: string): boolean {
  const t = text.trim();
  if (!t || t.length > 200 || /\s/.test(t) || /^[a-z]+:\/\//i.test(t)) return false;
  return SHOWN.test(t) && !/[()<>{}"'`|*?]/.test(t);
}

/** The highlighting language for a file name: its extension, a few spelled out. */
export function languageOf(path: string): string {
  const ext = path.toLowerCase().split(".").pop() ?? "";
  const names: Record<string, string> = {
    py: "python",
    js: "javascript",
    mjs: "javascript",
    ts: "typescript",
    yml: "yaml",
    sh: "bash",
    ps1: "powershell",
    md: "markdown",
    rs: "rust",
    rb: "ruby",
    txt: "text",
    log: "text",
    csv: "text",
  };
  return names[ext] ?? ext;
}
