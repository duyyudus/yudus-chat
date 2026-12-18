/** Things worked out from messages: text to copy, context used. */

import type { Msg } from "./store";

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

/** Seconds before the wait gets a label, and before it gets the hint about slow servers. */
const WAIT_LABEL_AFTER = 3;
const WAIT_HINT_AFTER = 20;

export function waitLabel(seconds: number): { label: string | null; hint: boolean } {
  if (seconds < WAIT_LABEL_AFTER) return { label: null, hint: false };
  const m = Math.floor(seconds / 60);
  const time = m ? `${m}m ${String(seconds % 60).padStart(2, "0")}s` : `${seconds}s`;
  return { label: `Waiting for the model · ${time}`, hint: seconds >= WAIT_HINT_AFTER };
}
