import { createContext, useContext } from "react";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { apiGet } from "@/lib/api";

/** The pane beside the chat: which file of which chat's folder it shows, or whose browser, and
 * how wide it is. */

export type PreviewKind = "html" | "image" | "document" | "markdown" | "text" | "other";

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

export const getFolderFiles = (chatId: string) =>
  apiGet<{ files: string[]; truncated: boolean }>(`/chats/${chatId}/files`);

export const PANE_WIDTH = { min: 320, default: 560 };

interface PreviewState {
  target: { chatId: string; path: string } | null;
  /** The chat whose browser the pane shows, in place of a file. */
  browser: string | null;
  /** Chats whose browser the user closed: it doesn't open by itself there any more. */
  browserClosed: string[];
  width: number;
  /** The file picker (any file of the folder), open for this chat. */
  picker: string | null;
  setPicker: (chatId: string | null) => void;
  show: (chatId: string, path: string) => void;
  close: () => void;
  showBrowser: (chatId: string) => void;
  /** The model started using the browser. */
  offerBrowser: (chatId: string) => void;
  closeBrowser: (chatId: string) => void;
  setWidth: (width: number) => void;
}

export const usePreview = create<PreviewState>()(
  persist(
    (set, get) => ({
      target: null,
      browser: null,
      browserClosed: [],
      width: PANE_WIDTH.default,
      picker: null,
      setPicker: (chatId) => set({ picker: chatId }),
      show: (chatId, path) => set({ target: { chatId, path }, browser: null }),
      close: () => set({ target: null }),
      showBrowser: (chatId) =>
        set((s) => ({
          browser: chatId,
          browserClosed: s.browserClosed.filter((id) => id !== chatId),
        })),
      offerBrowser: (chatId) => {
        // On a narrow window the pane would cover the chat.
        if (get().browserClosed.includes(chatId) || window.innerWidth < 1024) return;
        set({ browser: chatId });
      },
      closeBrowser: (chatId) =>
        set((s) => ({ browser: null, browserClosed: [...s.browserClosed, chatId] })),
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

/** How well a path matches one word of the query: higher is better, null if it doesn't. */
function wordScore(path: string, word: string): number | null {
  const lower = path.toLowerCase();
  const name = lower.slice(lower.lastIndexOf("/") + 1);
  const inName = name.indexOf(word);
  if (inName === 0) return 1000;
  if (inName > 0) return 900 - inName;
  const inPath = lower.indexOf(word);
  if (inPath >= 0) return 500 - Math.min(inPath, 400);
  // The letters in order, with gaps: `idxh` finds `index.html`.
  let at = 0;
  let gaps = 0;
  for (const ch of word) {
    const found = lower.indexOf(ch, at);
    if (found < 0) return null;
    gaps += found - at;
    at = found + 1;
  }
  return 100 - Math.min(gaps, 99);
}

/**
 * The files that match a query, best first: every word of it must be in the path (as text, or
 * its letters in order); a match in the file name beats one in its folders, and shorter paths
 * win ties. An empty query keeps the folder's order.
 */
export function rankFiles(files: string[], query: string, limit = 50): string[] {
  const words = query.toLowerCase().replace(/\\/g, "/").split(/\s+/).filter(Boolean);
  if (words.length === 0) return files.slice(0, limit);
  const scored: { path: string; score: number }[] = [];
  for (const path of files) {
    let total = 0;
    for (const w of words) {
      const s = wordScore(path, w);
      if (s === null) {
        total = -1;
        break;
      }
      total += s;
    }
    if (total >= 0) scored.push({ path, score: total });
  }
  scored.sort((a, b) => b.score - a.score || a.path.length - b.path.length);
  return scored.slice(0, limit).map((x) => x.path);
}
