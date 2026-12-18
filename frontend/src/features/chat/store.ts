/**
 * The open conversation. Kept in memory only: saved chats arrive with SQLite in M2.
 */

import { create } from "zustand";
import { persist } from "zustand/middleware";
import { streamChat, type ChatEvent, type ChatRequest, type Usage } from "@/lib/chatStream";

export interface Selection {
  endpointId: string;
  modelId: string;
}

/** The model picked in the header, remembered across reloads. */
export const useSelection = create<{
  selection: Selection | null;
  select: (s: Selection | null) => void;
}>()(
  persist((set) => ({ selection: null, select: (selection) => set({ selection }) }), {
    name: "yudus.selection",
  }),
);

export interface UserMessage {
  id: string;
  role: "user";
  content: string;
}

export interface AssistantMessage {
  id: string;
  role: "assistant";
  content: string;
  reasoning: string;
  model: string;
  status: "streaming" | "done" | "stopped" | "error";
  error?: string;
  finishReason?: string;
  usage?: Usage;
  /** When reasoning started streaming, and how long it took once it ended. */
  thinkStartedAt?: number;
  thinkMs?: number;
}

export type Message = UserMessage | AssistantMessage;

interface ChatState {
  messages: Message[];
  streaming: boolean;
  send: (text: string, selection: Selection) => void;
  /** Re-run the reply after the last user message (replaces it). */
  retry: (selection: Selection) => void;
  stop: () => void;
  reset: () => void;
}

let controller: AbortController | null = null;

const uid = () => crypto.randomUUID();

const nextFrame: (cb: () => void) => void =
  typeof requestAnimationFrame === "function"
    ? (cb) => requestAnimationFrame(cb)
    : (cb) => setTimeout(cb, 16);

export const useChat = create<ChatState>()((set, get) => {
  /** Patch one assistant reply. A no-op once the chat was reset, so stale streams can't leak in. */
  const patchReply = (id: string, fn: (m: AssistantMessage) => Partial<AssistantMessage>) =>
    set((s) => ({
      messages: s.messages.map((m) =>
        m.id === id && m.role === "assistant" ? { ...m, ...fn(m) } : m,
      ),
    }));

  async function run(selection: Selection) {
    controller?.abort();
    const ctrl = new AbortController();
    controller = ctrl;

    const history = get().messages;
    const req: ChatRequest = {
      endpoint_id: selection.endpointId,
      model: selection.modelId,
      messages: history
        .filter((m) => m.role === "user" || (m.status !== "error" && m.content))
        .map((m) => ({ role: m.role, content: m.content })),
    };
    const replyId = uid();
    const patchLast = (fn: (m: AssistantMessage) => Partial<AssistantMessage>) =>
      patchReply(replyId, fn);
    set({
      streaming: true,
      messages: [
        ...history,
        {
          id: replyId,
          role: "assistant",
          content: "",
          reasoning: "",
          model: selection.modelId,
          status: "streaming",
        },
      ],
    });

    // Deltas are buffered and applied once per frame, so long replies don't re-render per token.
    let pendingContent = "";
    let pendingReasoning = "";
    let scheduled = false;
    const flush = () => {
      scheduled = false;
      if (!pendingContent && !pendingReasoning) return;
      const c = pendingContent;
      const r = pendingReasoning;
      pendingContent = pendingReasoning = "";
      patchLast((m) => {
        const now = Date.now();
        const patch: Partial<AssistantMessage> = {
          content: m.content + c,
          reasoning: m.reasoning + r,
        };
        if (r && m.thinkStartedAt === undefined) patch.thinkStartedAt = now;
        const started = patch.thinkStartedAt ?? m.thinkStartedAt;
        if (c && started !== undefined && m.thinkMs === undefined) patch.thinkMs = now - started;
        return patch;
      });
    };
    const schedule = () => {
      if (!scheduled) {
        scheduled = true;
        nextFrame(flush);
      }
    };
    const finish = (patch: Partial<AssistantMessage>) => {
      flush();
      patchLast((m) => ({
        ...patch,
        thinkMs:
          m.thinkMs ?? (m.thinkStartedAt !== undefined ? Date.now() - m.thinkStartedAt : undefined),
      }));
    };

    try {
      for await (const ev of streamChat(req, ctrl.signal) as AsyncGenerator<ChatEvent>) {
        switch (ev.type) {
          case "reasoning_delta":
            pendingReasoning += ev.text;
            schedule();
            break;
          case "content_delta":
            pendingContent += ev.text;
            schedule();
            break;
          case "usage":
            patchLast(() => ({
              usage: {
                prompt_tokens: ev.prompt_tokens,
                completion_tokens: ev.completion_tokens,
                tok_per_s: ev.tok_per_s,
              },
            }));
            break;
          case "done":
            finish({ status: "done", finishReason: ev.finish_reason });
            break;
          case "error":
            finish({ status: "error", error: ev.message });
            break;
        }
      }
      // Stream ended without `done` or `error` (server or proxy cut it off).
      patchLast((m) =>
        m.status === "streaming" ? { status: "error", error: "The reply was cut off" } : {},
      );
    } catch (e) {
      if (ctrl.signal.aborted) finish({ status: "stopped" });
      else finish({ status: "error", error: e instanceof Error ? e.message : String(e) });
    } finally {
      if (controller === ctrl) {
        controller = null;
        set({ streaming: false });
      }
    }
  }

  return {
    messages: [],
    streaming: false,
    send(text, selection) {
      const content = text.trim();
      if (!content || get().streaming) return;
      set((s) => ({ messages: [...s.messages, { id: uid(), role: "user", content }] }));
      void run(selection);
    },
    retry(selection) {
      if (get().streaming) return;
      const msgs = get().messages;
      const lastUser = msgs.findLastIndex((m) => m.role === "user");
      if (lastUser < 0) return;
      set({ messages: msgs.slice(0, lastUser + 1) });
      void run(selection);
    },
    stop() {
      controller?.abort();
    },
    reset() {
      controller?.abort();
      controller = null;
      set({ messages: [], streaming: false });
    },
  };
});
