/** What the browser pane makes of the user's keys and of what they type in the address bar. */

/** Keys sent by name; letters go as text. */
export const SENT_KEYS = new Set([
  "Enter",
  "Tab",
  "Escape",
  "Backspace",
  "Delete",
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "Home",
  "End",
  "PageUp",
  "PageDown",
]);

/** The DevTools protocol's modifier bits. */
export function modifiersOf(e: {
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
}): number {
  return (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0);
}

/** Part of a path in an address; a drive keeps its colon. */
const encodePart = (part: string) => encodeURIComponent(part).replace(/%3A/gi, ":");

/** The address for what was typed: a web address, a file, else a search. */
export function toAddress(typed: string): string | null {
  const t = typed.trim();
  if (!t) return null;
  if (/^(https?:\/\/|file:)/i.test(t)) return t;
  // A file's path, as copied from the file manager (Windows puts it in quotes).
  const path = t.replace(/^"(.*)"$/, "$1").replaceAll("\\", "/");
  if (/^[a-z]:\//i.test(path) || /^\/[^/]/.test(path)) {
    return `file://${path.startsWith("/") ? "" : "/"}${path.split("/").map(encodePart).join("/")}`;
  }
  if (/^(localhost|127(\.\d+){3}|\[::1\])(:\d+)?([/?#]|$)/i.test(t)) return `http://${t}`;
  const host = t.split(/[/?#]/, 1)[0]!;
  if (!/\s/.test(t) && /^[^\s.:]+(\.[^\s.:]+)+(:\d+)?$/.test(host)) return `https://${t}`;
  return `https://duckduckgo.com/?q=${encodeURIComponent(t)}`;
}
