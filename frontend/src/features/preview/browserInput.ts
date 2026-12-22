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

/** The address for what was typed: a web address, else a search. */
export function toAddress(typed: string): string | null {
  const t = typed.trim();
  if (!t) return null;
  if (/^https?:\/\//i.test(t)) return t;
  const host = t.split(/[/?#]/, 1)[0]!;
  if (!/\s/.test(t) && /^[^\s.:]+(\.[^\s.:]+)+(:\d+)?$/.test(host)) return `https://${t}`;
  return `https://duckduckgo.com/?q=${encodeURIComponent(t)}`;
}
