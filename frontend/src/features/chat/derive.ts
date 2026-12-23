/** Things worked out from messages: text to copy, context used. */

import type { Msg, ToolCall } from "./store";

/** Everything the reply wrote, for copying: each round's text and the final text. */
export function replyText(m: Msg): string {
  return [...m.rounds.map((r) => r.content), m.content]
    .map((t) => t.trim())
    .filter(Boolean)
    .join("\n\n");
}

/** How much of the context the conversation fills, from the latest reply's token counts. */
export function contextUsed(path: Msg[]): number | null {
  for (let i = path.length - 1; i >= 0; i--) {
    const u = path[i]!.usage;
    if (path[i]!.role !== "assistant" || !u) continue;
    if (u.context_tokens != null) return u.context_tokens;
    if (u.prompt_tokens != null) return u.prompt_tokens + (u.completion_tokens ?? 0);
  }
  return null;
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

/**
 * The files these calls made, each once, as the last call left it: `run_python`'s, and with
 * `own` (a chat in its own folder, which the user doesn't see otherwise) the file tools' too.
 */
export function madeBy(calls: ToolCall[], own = false): MadeFile[] {
  const all = calls.flatMap((c) => {
    if (own && FILE_WRITERS.includes(c.name) && c.status === "done" && c.meta?.path) {
      return [{ path: c.meta.path as string, bytes: c.meta.bytes as number | undefined }];
    }
    return (c.meta?.files as MadeFile[] | undefined) ?? [];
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
    r.calls.some(
      (c) => FILE_WRITERS.includes(c.name) && (c.status === "done" || c.status === "unknown"),
    ),
  );
}
