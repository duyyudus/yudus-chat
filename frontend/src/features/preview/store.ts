import { createContext, useContext, useMemo } from "react";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { ApiError, apiGet } from "@/lib/api";
import { isFullPath } from "@/lib/paths";
import { within } from "@/lib/within";

/** The pane beside the chat: which file it shows (of the chat's folder, or elsewhere), or whose browser, and
 * how wide it is. */

export type PreviewKind = "html" | "image" | "document" | "markdown" | "text" | "other";

export interface PreviewInfo {
  /** Relative to the chat's folder, or the full path of a file elsewhere; a folder's `index.html` when a folder was asked for. */
  path: string;
  /** Where the file is served: `/preview/{chat}/{key}/{path}`, sandboxed. */
  url: string;
  kind: PreviewKind;
  size: number;
  /** Another text when the file is another one or changed; for an HTML page, also when a file beside
   *  it did (its CSS and scripts). */
  version: string;
}

/** What the backend says about a file: what it is, or why it can't be shown (`gone`: it isn't
 *  there). Either holds until the backend says something else. */
export type Checked = { info: PreviewInfo } | { info: null; refused: string; gone: boolean };

/** How long the backend may take to say what a file is, and to send its content. */
const CHECK_LIMIT = 10_000;
const CONTENT_LIMIT = 20_000;

/** Ask about a file. It fails only if there is no clear answer. `folder`: the one the file is in (as
 *  `folder` of a reply), refused if the chat works in another one by now. */
export async function checkFile(
  chatId: string,
  path: string,
  folder?: string,
  stop?: AbortSignal,
): Promise<Checked> {
  const url =
    `/chats/${chatId}/preview?path=${encodeURIComponent(path)}` +
    (folder === undefined ? "" : `&folder=${encodeURIComponent(folder)}`);
  try {
    const ask = (signal: AbortSignal) => apiGet<PreviewInfo>(url, { signal });
    return { info: await within(CHECK_LIMIT, ask, stop) };
  } catch (e) {
    if (!(e instanceof ApiError) || e.status < 400 || e.status >= 500) throw e;
    return { info: null, refused: e.message, gone: e.status === 404 };
  }
}

const getContent = <T>(
  info: PreviewInfo,
  read: (res: Response) => Promise<T>,
  stop?: AbortSignal,
) =>
  within(
    CONTENT_LIMIT,
    async (signal) => {
      const res = await fetch(info.url, { cache: "no-store", signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return read(res);
    },
    stop,
  );

/** Text as Windows programs save it too: UTF-16 with its mark, or, if it isn't UTF-8, the old
 *  Western encoding. */
export function decodeText(bytes: Uint8Array): string {
  if (bytes[0] === 0xff && bytes[1] === 0xfe) return new TextDecoder("utf-16le").decode(bytes);
  if (bytes[0] === 0xfe && bytes[1] === 0xff) return new TextDecoder("utf-16be").decode(bytes);
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return new TextDecoder("windows-1252").decode(bytes);
  }
}

/** The content of a file, or an error that says why not. */
export const getText = (info: PreviewInfo, stop?: AbortSignal) =>
  getContent(info, async (res) => decodeText(new Uint8Array(await res.arrayBuffer())), stop);
export const getPicture = (info: PreviewInfo, stop?: AbortSignal) =>
  getContent(info, (res) => res.blob(), stop);

export const getFolderFiles = (chatId: string, folder: string) =>
  apiGet<{ files: string[]; truncated: boolean }>(
    `/chats/${chatId}/files?folder=${encodeURIComponent(folder)}`,
  );

export const PANE_WIDTH = { min: 320, default: 560 };

interface PreviewState {
  target: { chatId: string; path: string; folder?: string } | null;
  /** The chat whose browser the pane shows, in place of a file. */
  browser: string | null;
  width: number;
  /** The file picker, open for this chat. */
  picker: string | null;
  setPicker: (chatId: string | null) => void;
  /** `folder`: the one `path` is in. A full path is the same file whatever folder the chat has. */
  show: (chatId: string, path: string, folder?: string) => void;
  close: () => void;
  /** Only when the user asks: the model's browser works in the background. */
  showBrowser: (chatId: string) => void;
  closeBrowser: () => void;
  setWidth: (width: number) => void;
}

export const usePreview = create<PreviewState>()(
  persist(
    (set) => ({
      target: null,
      browser: null,
      width: PANE_WIDTH.default,
      picker: null,
      setPicker: (chatId) => set({ picker: chatId }),
      show: (chatId, path, folder) =>
        set({
          target: { chatId, path, folder: isFullPath(path) ? undefined : folder },
          browser: null,
        }),
      close: () => set({ target: null }),
      showBrowser: (chatId) => set({ browser: chatId }),
      closeBrowser: () => set({ browser: null }),
      setWidth: (width) => set({ width: Math.max(PANE_WIDTH.min, Math.round(width)) }),
    }),
    { name: "yudus.preview", partialize: (s) => ({ width: s.width }) },
  ),
);

/** How files named here are opened. */
export interface FileLinks {
  /** Opens a file in the pane: of the folder, or elsewhere by its full path. */
  open: (path: string, folder?: string) => void;
  /** The folder the chat works in now, "" for its own. */
  current: string;
  /** The one the files are in, if that is known. */
  folder?: string;
  /** Why they can't be opened: the chat works in another folder now, where the same path is
   *  another file. */
  moved: string | null;
}
/** Null where there's no folder. */
export const FileLinkContext = createContext<FileLinks | null>(null);
export const useFileLink = () => useContext(FileLinkContext);

/** The links of a reply that worked in `folder`. */
export function useLinksIn(folder: string | undefined): FileLinks | null {
  const links = useContext(FileLinkContext);
  return useMemo(() => {
    if (!links || folder === undefined) return links;
    const where = folder || "the chat's own folder";
    const moved =
      folder === links.current ? null : `In ${where}. The chat works in another folder now.`;
    return { ...links, folder, moved, open: (path) => links.open(path, folder) };
  }, [links, folder]);
}

// Extensions worth a link: what the pane shows well.
const SHOWN =
  /\.(html?|md|markdown|txt|png|jpe?g|gif|webp|avif|svg|ico|bmp|css|js|mjs|ts|tsx|jsx|json|py|csv|toml|ya?ml|ini|cfg|xml|sh|ps1|bat|sql|rs|go|java|c|h|cpp|hpp|cs|rb|php|lua|r|log)$/i;

/** Whether inline code in a reply (`site/index.html`) reads as a file to open. */
export function looksLikeFile(text: string): boolean {
  const t = text.trim();
  // Not a file on a server: asking for it signs in there, which one click shouldn't do.
  if (/^[\\/]{2}/.test(t)) return false;
  if (!t || t.length > 200 || /\s/.test(t) || /^[a-z]+:\/\//i.test(t)) return false;
  return SHOWN.test(t) && !/[()<>{}"'`|*?]/.test(t);
}

/** The highlighting language for a file name: its extension, a few spelled out. */
export function languageOf(path: string): string {
  const name = path.toLowerCase().split(/[\\/]/).pop() ?? "";
  if (!name.includes(".")) return "text";
  const ext = name.split(".").pop() ?? "";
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

/** What was typed in the picker, if it is a full path: without the quotes that Explorer's "Copy as
 *  path" puts around it. */
export function typedPath(query: string): string | null {
  let path = query.trim();
  // Only pairs: a name can end with an apostrophe.
  while (/^(["']).*\1$/.test(path) && path.length > 1) path = path.slice(1, -1).trim();
  return isFullPath(path) && path.length > 1 ? path : null;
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
