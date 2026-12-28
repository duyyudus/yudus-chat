/** Things worked out from messages: text to copy, context used. */

import type { ContextParts } from "@/lib/api";
import { formatTokens } from "@/lib/models";
import type { Msg, ToolCall } from "./store";

/** Everything the reply wrote, for copying: each round's text and the final text. */
export function replyText(m: Msg): string {
  return [...m.rounds.map((r) => r.content), m.content]
    .map((t) => t.trim())
    .filter(Boolean)
    .join("\n\n");
}

/** How much of the context the conversation fills, from the latest reply's token counts, and
 * what with. */
export function contextUse(path: Msg[]): { used: number; parts: ContextParts | null } | null {
  for (let i = path.length - 1; i >= 0; i--) {
    const u = path[i]!.usage;
    if (path[i]!.role !== "assistant" || !u) continue;
    const parts = u.context_parts ?? null;
    if (u.context_tokens != null) return { used: u.context_tokens, parts };
    if (u.prompt_tokens != null)
      return { used: u.prompt_tokens + (u.completion_tokens ?? 0), parts: null };
  }
  return null;
}

export const contextUsed = (path: Msg[]): number | null => contextUse(path)?.used ?? null;

/** Each part's label and its colour (`--color-part-…`). */
const PART_LABELS: [keyof ContextParts, string, string][] = [
  ["fixed", "System prompt and tools", "system"],
  ["system", "System prompt", "system"],
  ["tools", "Tool definitions", "tools"],
  ["summary", "Summary of older messages", "summary"],
  ["messages", "Your messages and files", "messages"],
  ["replies", "Replies", "replies"],
  ["tool_calls", "Tool calls and results", "tool-calls"],
];

/** The context meter's tooltip: the total, then a "label⇥value" row for each part,
 * with its colour and size for the bar (see components/Tooltip.tsx). */
export function contextTip(used: number, size: number | null, parts: ContextParts | null): string {
  const total = size
    ? `Context: ${used.toLocaleString()} of ${size.toLocaleString()} tokens (${Math.round(Math.min(1, used / size) * 100)}%)`
    : `Context: ${used.toLocaleString()} tokens`;
  if (!parts) return total;
  const rows = PART_LABELS.filter(([k]) => parts[k] || (k === "fixed" && parts[k] === 0)).map(
    ([k, label, color]) =>
      parts[k]
        ? `${label}\t~${formatTokens(parts[k])}\t--color-part-${color}\t${parts[k]}`
        : `${label}\tnot known`,
  );
  if (size) rows.push(`Free\t${formatTokens(Math.max(0, size - used))}`);
  return [total, ...rows].join("\n");
}

/** Share of the context at which the composer warns that the chat is nearly full. */
export const CONTEXT_WARN = 0.85;

/** Notes for the reply's stats line about the context. `size` is the model's context. */
export function contextNotes(m: Msg, size: number | null | undefined): string[] {
  const notes: string[] = [];
  if (m.finishReason === "length") {
    const used = m.usage?.context_tokens;
    // Stopped for length with the context (nearly) used up: it ran out of room, not max_tokens.
    notes.push(size && used && used >= size * 0.97 ? "context full" : "hit max tokens");
  }
  if (m.contextTrimmed) {
    const n = m.contextTrimmed;
    notes.push(`${n} older tool call${n === 1 ? "" : "s"} shortened to fit`);
  }
  return notes;
}

/** Seconds before the wait gets a label, and before it gets the hint about slow servers. */
const WAIT_LABEL_AFTER = 3;
const WAIT_HINT_AFTER = 20;

/** `progress`: how much of the prompt has been read (0 to 1), from servers that report it. */
export function waitLabel(
  seconds: number,
  progress?: number,
): { label: string | null; hint: boolean } {
  if (seconds < WAIT_LABEL_AFTER) return { label: null, hint: false };
  const m = Math.floor(seconds / 60);
  const time = m ? `${m}m ${String(seconds % 60).padStart(2, "0")}s` : `${seconds}s`;
  if (progress !== undefined) {
    return { label: `Reading the prompt · ${Math.floor(progress * 100)}% · ${time}`, hint: false };
  }
  return { label: `Waiting for the model · ${time}`, hint: seconds >= WAIT_HINT_AFTER };
}

export interface MadeFile {
  /** In the chat's own folder. */
  path: string;
  bytes?: number;
}

/** The tools that change files in the chat's folder (most show a diff). */
export const FILE_WRITERS = [
  "write_file",
  "edit_file",
  "write_workbook",
  "edit_workbook",
  "format_workbook",
  "write_document",
  "browser_save",
  "copy_file",
];

/** Whether a call works on a file in the chat's folder: a file tool, or a helper whose report the
 *  app saved. */
const writesFile = (c: ToolCall) =>
  FILE_WRITERS.includes(c.name) || (c.name === "task" && !!c.meta?.path);

/**
 * The files these calls made, each once, as the last call left it: `run_python`'s, and with
 * `own` (a chat in its own folder, which the user doesn't see otherwise) the file tools' too.
 */
export function madeBy(calls: ToolCall[], own = false): MadeFile[] {
  const all = calls.flatMap((c) => {
    if (own && writesFile(c) && c.status === "done" && c.meta?.path) {
      return [{ path: c.meta.path as string, bytes: c.meta.bytes as number | undefined }];
    }
    // For a listing or a search, `files` is how many it found.
    return Array.isArray(c.meta?.files) ? (c.meta.files as MadeFile[]) : [];
  });
  return [...new Map(all.map((f) => [f.path, f])).values()];
}

/**
 * The web page a reply made or changed, to open once it is done: an `index.html` if there is one,
 * else the last. Not those it only copied or downloaded.
 */
export function pageMade(m: Msg): string | null {
  const calls = m.rounds
    .flatMap((r) => r.calls)
    .filter((c) => c.name !== "copy_file" && c.name !== "browser_save");
  const pages = madeBy(calls, true)
    .map((f) => f.path)
    .filter((p) => /\.html?$/i.test(p));
  return pages.find((p) => /(^|[\\/])index\.html?$/i.test(p)) ?? pages.at(-1) ?? null;
}

/** Whether a reply changed files in the chat's folder (so it may have something to undo). */
export function changesFiles(m: Msg): boolean {
  return m.rounds.some((r) =>
    r.calls.some((c) => writesFile(c) && (c.status === "done" || c.status === "unknown")),
  );
}
