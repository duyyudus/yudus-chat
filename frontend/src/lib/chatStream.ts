/** `POST /api/chat`: one streamed reply, as typed events. */

import { errorFrom } from "./api";
import { parseSse } from "./sse";

export interface ChatRequest {
  endpoint_id: string;
  model: string;
  messages: { role: "system" | "user" | "assistant"; content: string }[];
  system_prompt?: string;
  params?: Record<string, number | null>;
}

export interface Usage {
  prompt_tokens: number | null;
  completion_tokens: number | null;
  tok_per_s: number | null;
}

export type ChatEvent =
  | { type: "message_start"; message_id: string; model: string }
  | { type: "reasoning_delta"; text: string }
  | { type: "content_delta"; text: string }
  | ({ type: "usage" } & Usage)
  | { type: "done"; finish_reason: string }
  | { type: "error"; message: string };

const KNOWN = new Set([
  "message_start",
  "reasoning_delta",
  "content_delta",
  "usage",
  "done",
  "error",
]);

export async function* streamChat(
  req: ChatRequest,
  signal: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(req),
    signal,
  });
  if (!res.ok) throw await errorFrom(res);
  if (!res.body) throw new Error("Empty response");
  for await (const { event, data } of parseSse(res.body)) {
    if (!KNOWN.has(event)) continue;
    yield { type: event, ...JSON.parse(data) } as ChatEvent;
  }
}
