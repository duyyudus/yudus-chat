/** Streamed replies: `POST /chats/{id}/messages`, `/regenerate`, and `GET /chats/{id}/stream`. */

import { errorFrom, type ContextParts, type ServerMessage, type ToolCallStatus } from "./api";
import { parseSse } from "./sse";

export interface Usage {
  prompt_tokens: number | null;
  completion_tokens: number | null;
  tok_per_s: number | null;
  context_tokens?: number | null;
  context_parts?: ContextParts | null;
}

export type ChatEvent =
  | ({ type: "user_message" } & ServerMessage)
  | {
      type: "message_start";
      message_id: string;
      parent_id: string;
      model: string;
      created_at?: string;
      folder?: string | null;
    }
  | { type: "reasoning_delta"; text: string }
  | { type: "content_delta"; text: string }
  | {
      type: "tool_call";
      round: number;
      call_id: string;
      name: string;
      arguments: unknown;
      think_ms?: number | null;
    }
  | {
      type: "tool_status";
      call_id: string;
      status: "queued" | "running" | "needs_approval";
      /** With needs_approval: which question this is; the answer names it. */
      approval_id?: string;
      /** With needs_approval, after the tool was set to ask again: "Always allow" names it. */
      always_id?: string;
      /** With needs_approval: the arguments as the tool will get them. */
      arguments?: unknown;
      /** With needs_approval: what the tool would do (a file change's diff). */
      meta?: Record<string, unknown>;
      started_at?: number;
    }
  /** What a long call (a helper) has done so far. */
  | { type: "tool_progress"; call_id: string; meta: Record<string, unknown> }
  | {
      type: "tool_result";
      call_id: string;
      ok: boolean;
      status?: ToolCallStatus;
      summary: string;
      meta: Record<string, unknown>;
      duration_ms: number;
      cached?: boolean;
      /** If the call's arguments had to be mended (names, types): as the tool got them. */
      arguments?: unknown;
    }
  | ({ type: "usage" } & Usage)
  | { type: "done"; finish_reason: string; think_ms?: number | null; duration_ms?: number | null }
  | { type: "error"; message: string; duration_ms?: number | null }
  | { type: "context_trimmed"; count: number }
  /** The conversation is full: the model sums up its older part. Then `compacted`, with null if
   * that didn't work. */
  | { type: "compacting" }
  | { type: "compacted"; summary: string | null; before?: number; after?: number }
  /** Stop was asked for; `done` follows once nothing of the reply runs any more. */
  | { type: "stopping" }
  /** llama.cpp: prompt tokens read so far, of those not already cached. */
  | { type: "prompt_progress"; processed: number; total: number }
  | { type: "title"; chat_id: string; title: string };

const KNOWN = new Set([
  "user_message",
  "message_start",
  "reasoning_delta",
  "content_delta",
  "tool_call",
  "tool_status",
  "tool_progress",
  "tool_result",
  "usage",
  "done",
  "error",
  "context_trimmed",
  "compacting",
  "compacted",
  "stopping",
  "prompt_progress",
  "title",
]);

export type StreamRequest =
  | {
      kind: "send";
      chatId: string;
      content: string;
      /** Ids of files uploaded for this message. */
      attachments?: string[];
      /** Omit to continue from the active leaf; null for a new first message. */
      parentId?: string | null;
      endpointId: string;
      model: string;
      /** The id the new message gets: tells later whether it was taken. */
      newId: string;
    }
  | {
      kind: "regenerate";
      chatId: string;
      messageId: string;
      endpointId: string;
      model: string;
      /** Use this model for this reply only; the chat keeps its own. */
      once?: boolean;
      /** The id the new reply gets. */
      newId: string;
    }
  /** `messageId`: follow only this reply; `sentAs`: the `newId` it was asked for with. */
  | { kind: "attach"; chatId: string; messageId: string | null; sentAs: string | null };

function toFetch(req: StreamRequest): [string, RequestInit] {
  const headers = { "Content-Type": "application/json", Accept: "text/event-stream" };
  switch (req.kind) {
    case "send":
      return [
        `/api/chats/${req.chatId}/messages`,
        {
          method: "POST",
          headers,
          body: JSON.stringify({
            content: req.content,
            ...(req.attachments?.length ? { attachments: req.attachments } : {}),
            ...(req.parentId !== undefined ? { parent_id: req.parentId } : {}),
            endpoint_id: req.endpointId,
            model: req.model,
            new_id: req.newId,
          }),
        },
      ];
    case "regenerate":
      return [
        `/api/chats/${req.chatId}/regenerate`,
        {
          method: "POST",
          headers,
          body: JSON.stringify({
            message_id: req.messageId,
            endpoint_id: req.endpointId,
            model: req.model,
            ...(req.once ? { once: true } : {}),
            new_id: req.newId,
          }),
        },
      ];
    case "attach":
      return [
        `/api/chats/${req.chatId}/stream${req.messageId ? `?message_id=${req.messageId}` : ""}`,
        { headers: { Accept: "text/event-stream" } },
      ];
  }
}

/** Yields the reply's events. Ends without events if there is nothing to attach to (204). */
export async function* streamChat(
  req: StreamRequest,
  signal: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const [url, init] = toFetch(req);
  const res = await fetch(url, { ...init, signal });
  if (!res.ok) throw await errorFrom(res);
  if (res.status === 204) return;
  if (!res.body) throw new Error("Empty response");
  for await (const { event, data } of parseSse(res.body)) {
    if (!KNOWN.has(event)) continue;
    yield { type: event, ...JSON.parse(data) } as ChatEvent;
  }
}
