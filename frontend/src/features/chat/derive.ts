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
