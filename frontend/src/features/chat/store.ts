/**
 * The open chat (and, with the same code, each side chat: see side.ts): its message tree, the active path, and the reply being streamed.
 *
 * Saved and temporary chats both live on the backend; this store mirrors the open one and
 * applies streamed events to it. A chat is created on the backend with its first message.
 */

import { createContext, useContext } from "react";
import { create, createStore, useStore, type StateCreator, type StoreApi } from "zustand";
import { persist } from "zustand/middleware";
import { useUi } from "@/app/ui";
import {
  createChat,
  deleteChat,
  getChat,
  keepChat,
  stopChat,
  updateChat,
  uploadAttachment,
  type AttachmentMeta,
  type ChatMeta,
  type ChatPatch,
  type Params,
  type ServerMessage,
  type ServerRound,
  type ToolCallStatus,
  type ToolSwitches,
  answerToolCall,
  undoReply,
} from "@/lib/api";
import { streamChat, type ChatEvent, type StreamRequest, type Usage } from "@/lib/chatStream";
import type { PendingFile } from "@/lib/files";
import { chatsKey, queryClient, refreshChatList } from "@/lib/queryClient";
import { childrenIndex, newestLeaf, pathTo } from "./tree";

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

export type MessageStatus = "streaming" | "done" | "stopped" | "error";

export interface ToolCall {
  id: string;
  name: string;
  arguments: unknown;
  status: ToolCallStatus;
  ok?: boolean;
  summary?: string;
  meta?: Record<string, unknown>;
  /** When it started running (ms since 1970), while it runs. */
  startedAt?: number;
  durationMs?: number;
  cached?: boolean;
}

/** A file on a user message. `previewUrl` shows an image before its upload finishes. */
export interface Attached extends AttachmentMeta {
  previewUrl?: string;
}

/** Text the model wrote before a batch of tool calls, and the calls. */
export interface Round {
  content: string;
  reasoning: string;
  thinkMs?: number;
  calls: ToolCall[];
}

export interface Msg {
  id: string;
  parentId: string | null;
  role: "user" | "assistant";
  content: string;
  reasoning: string;
  model: string | null;
  status: MessageStatus;
  createdAt: string;
  error?: string;
  finishReason?: string;
  usage?: Usage;
  /** Older tool results left out of the request to fit the context. */
  contextTrimmed?: number;
  /** While waiting: how much of the prompt the server has read (0 to 1), if it says. */
  promptProgress?: number;
  /** When reasoning started streaming (client clock), and how long it took once it ended. */
  thinkStartedAt?: number;
  thinkMs?: number;
  /** Tool rounds before the final text (`content` / `reasoning` above). */
  rounds: Round[];
  /** Files attached to a user message. */
  attachments: Attached[];
  /** The skill a user message picked with `/name`. */
  skill?: { name: string; text: string };
  /** The user undid this reply's file changes. */
  undone?: boolean;
}

export interface Draft {
  system_prompt: string | null;
  params: Params;
  tools: ToolSwitches | null;
  /** Skills switched on or off for this chat; others follow Settings. */
  skills?: ToolSwitches | null;
  /** The folder to work in (checked already); a temporary chat can't have one. */
  work_dir?: string | null;
}

export interface ChatState {
  /** Null until the first message creates the chat on the backend. */
  chat: ChatMeta | null;
  messages: Record<string, Msg>;
  leafId: string | null;
  streaming: boolean;
  loading: boolean;
  loadError: string | null;
  /** New-chat screen: start the next chat as a temporary one. */
  temporary: boolean;
  /** Chat settings picked before the chat exists. */
  draft: Draft;
  /** Text the new chat's message box starts with ("Continue in a new chat"). */
  prefill: string | null;

  open: (chatId: string) => Promise<void>;
  newChat: (opts?: { temporary?: boolean; prefill?: string; draft?: Draft }) => void;
  setTemporary: (on: boolean) => void;
  send: (text: string, selection: Selection, files?: PendingFile[]) => Promise<void>;
  edit: (messageId: string, text: string, selection: Selection) => Promise<void>;
  /** `once`: use this model for this reply only; the chat keeps its own. */
  regenerate: (messageId: string, selection: Selection, once?: boolean) => Promise<void>;
  switchBranch: (messageId: string, dir: -1 | 1) => void;
  stop: () => void;
  /** Run or skip a tool call that waits for approval; `always` allows the tool in this chat. */
  answerTool: (callId: string, approve: boolean, always?: boolean) => Promise<void>;
  /** Answer the model's question (the question tool), or skip it with null. */
  answerQuestion: (callId: string, answer: string | null) => Promise<boolean>;
  /** Undo a reply's file changes, and those of `replies` (the later ones the user was shown). */
  undo: (messageId: string, replies: string[]) => Promise<void>;
  /** System prompt, sampling or title; before the chat exists this edits the draft. */
  update: (
    patch: Pick<
      ChatPatch,
      | "title"
      | "system_prompt"
      | "params"
      | "tools"
      | "skills"
      | "allow_tools"
      | "pinned"
      | "work_dir"
    >,
  ) => Promise<void>;
  keep: () => Promise<void>;
  /** Forget the open chat without touching the backend (it was deleted elsewhere). */
  dropIfOpen: (chatIds: string[]) => void;
}

const emptyDraft = (): Draft => ({ system_prompt: null, params: {}, tools: null });

const blank = () => ({
  chat: null,
  messages: {},
  leafId: null,
  streaming: false,
  loading: false,
  loadError: null,
  draft: emptyDraft(),
  prefill: null,
});

/** A passage of a chat, and the message it is from. */
export interface Passage {
  chatId: string;
  messageId: string;
  quote: string;
}

const tempId = () => `tmp-${crypto.randomUUID()}`;
const nowIso = () => new Date().toISOString();

const nextFrame: (cb: () => void) => void =
  typeof requestAnimationFrame === "function"
    ? (cb) => requestAnimationFrame(cb)
    : (cb) => setTimeout(cb, 16);

const isPending = (c: ToolCall) => c.status === "running" || c.status === "needs_approval";

export function contentText(content: ServerMessage["content"]): string {
  if (typeof content === "string") return content;
  return content
    .filter((p) => p.type === "text")
    .map((p) => (p.type === "text" ? (p.text ?? "") : ""))
    .join("\n");
}

export function contentAttachments(content: ServerMessage["content"]): AttachmentMeta[] {
  if (typeof content === "string") return [];
  return content.filter((p): p is AttachmentMeta => p.type === "attachment");
}

function roundFromServer(r: ServerRound): Round {
  return {
    content: r.content ?? "",
    reasoning: r.reasoning ?? "",
    ...(r.think_ms != null ? { thinkMs: r.think_ms } : {}),
    calls: (r.calls ?? []).map((c) => ({
      id: c.id,
      name: c.name,
      arguments: c.arguments,
      status: c.status,
      ok: c.ok,
      summary: c.summary,
      meta: c.meta,
      startedAt: c.started_at,
      durationMs: c.duration_ms,
      cached: c.cached,
    })),
  };
}

export function fromServer(m: ServerMessage): Msg | null {
  if (m.role !== "user" && m.role !== "assistant") return null;
  const s = m.stats ?? {};
  const msg: Msg = {
    id: m.id,
    parentId: m.parent_id,
    role: m.role,
    content: contentText(m.content),
    reasoning: m.reasoning ?? "",
    model: m.model_id,
    status: m.role === "user" ? "done" : (s.status ?? "done"),
    createdAt: m.created_at,
    rounds: (m.tool_calls ?? []).map(roundFromServer),
    attachments: contentAttachments(m.content),
  };
  const skill = Array.isArray(m.content) ? m.content.find((p) => p.type === "skill") : undefined;
  if (skill) msg.skill = { name: skill.name, text: skill.text };
  if (s.error) msg.error = s.error;
  if (s.finish_reason) msg.finishReason = s.finish_reason;
  if (s.context_trimmed) msg.contextTrimmed = s.context_trimmed;
  if (s.undone) msg.undone = true;
  if (s.think_ms != null) msg.thinkMs = s.think_ms;
  if (s.completion_tokens != null || s.tok_per_s != null) {
    msg.usage = {
      prompt_tokens: s.prompt_tokens ?? null,
      completion_tokens: s.completion_tokens ?? null,
      tok_per_s: s.tok_per_s ?? null,
      context_tokens: s.context_tokens ?? null,
    };
  }
  return msg;
}

/** Remove a temporary chat from the backend (fire and forget). */
function discard(chat: ChatMeta | null) {
  if (chat?.temporary) void deleteChat(chat.id).catch(() => {});
}

/** The siblings of a message (itself included), oldest first, and its position among them. */
export function siblingsOf(messages: Record<string, Msg>, id: string) {
  const msg = messages[id];
  if (!msg) return { list: [] as Msg[], index: -1 };
  const list = childrenIndex(messages).get(msg.parentId ?? "") ?? [];
  return { list, index: list.findIndex((m) => m.id === id) };
}

/** One chat's state. `passage` makes it a side chat about what it returns. */
const chatState =
  (passage?: () => Passage): StateCreator<ChatState> =>
  (set, get) => {
    let controller: AbortController | null = null;
    let stopRequested = false;
    /** A side chat that was closed. */
    let closed = false;

    /** Only touch state while `chatId` is still the open chat. */
    const isOpen = (chatId: string) => get().chat?.id === chatId;

    const patchMsg = (chatId: string, id: string, fn: (m: Msg) => Partial<Msg>) => {
      if (!isOpen(chatId)) return;
      set((s) => {
        const m = s.messages[id];
        return m ? { messages: { ...s.messages, [id]: { ...m, ...fn(m) } } } : {};
      });
    };

    /** Replace a client-side id with the server's, keeping children and the leaf pointing at it. */
    const rekey = (chatId: string, oldId: string, newId: string, patch: Partial<Msg> = {}) => {
      if (!isOpen(chatId) || oldId === newId) return;
      set((s) => {
        const old = s.messages[oldId];
        if (!old) return {};
        const messages: Record<string, Msg> = {};
        for (const [k, m] of Object.entries(s.messages)) {
          if (k === oldId) continue;
          messages[k] = m.parentId === oldId ? { ...m, parentId: newId } : m;
        }
        messages[newId] = { ...old, ...patch, id: newId };
        return { messages, leafId: s.leafId === oldId ? newId : s.leafId };
      });
    };

    const addMsgs = (...msgs: Msg[]) =>
      set((s) => {
        const messages = { ...s.messages };
        for (const m of msgs) messages[m.id] = m;
        return { messages, leafId: msgs[msgs.length - 1]!.id };
      });

    const placeholder = (parentId: string | null, model: string): Msg => ({
      id: tempId(),
      parentId,
      role: "assistant",
      content: "",
      reasoning: "",
      model,
      status: "streaming",
      createdAt: nowIso(),
      rounds: [],
      attachments: [],
    });

    /** Apply `fn` to one tool call of the reply. */
    const patchCall = (
      chatId: string,
      msgId: string,
      callId: string,
      fn: (c: ToolCall) => Partial<ToolCall>,
    ) =>
      patchMsg(chatId, msgId, (m) => ({
        rounds: m.rounds.map((r) =>
          r.calls.some((c) => c.id === callId)
            ? { ...r, calls: r.calls.map((c) => (c.id === callId ? { ...c, ...fn(c) } : c)) }
            : r,
        ),
      }));

    /** Stream one reply into the open chat. `userId`/`replyId` are optimistic client ids. */
    async function run(req: StreamRequest, ids: { userId?: string; replyId?: string }) {
      controller?.abort();
      const ctrl = new AbortController();
      controller = ctrl;
      stopRequested = false;
      const chatId = req.chatId;
      let replyId = ids.replyId ?? null;
      set({ streaming: true });

      // Deltas are buffered and applied once per frame, so long replies don't re-render per token.
      let pendingContent = "";
      let pendingReasoning = "";
      let scheduled = false;
      const flush = () => {
        scheduled = false;
        if ((!pendingContent && !pendingReasoning) || !replyId) return;
        const c = pendingContent;
        const r = pendingReasoning;
        pendingContent = pendingReasoning = "";
        patchMsg(chatId, replyId, (m) => {
          const now = Date.now();
          const patch: Partial<Msg> = { content: m.content + c, reasoning: m.reasoning + r };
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
      const finish = (patch: Partial<Msg>) => {
        flush();
        if (!replyId) return;
        patchMsg(chatId, replyId, (m) => ({
          ...patch,
          rounds: m.rounds.map((r) =>
            r.calls.some(isPending)
              ? {
                  ...r,
                  calls: r.calls.map((c) =>
                    isPending(c) ? { ...c, status: "cancelled" as const } : c,
                  ),
                }
              : r,
          ),
          thinkMs:
            patch.thinkMs ??
            m.thinkMs ??
            (m.thinkStartedAt !== undefined ? Date.now() - m.thinkStartedAt : undefined),
        }));
      };

      try {
        for await (const ev of streamChat(req, ctrl.signal) as AsyncGenerator<ChatEvent>) {
          if (!isOpen(chatId)) break;
          switch (ev.type) {
            case "user_message": {
              const real = fromServer(ev);
              if (!real) break;
              if (ids.userId && get().messages[ids.userId]) {
                const previews = new Map(
                  (get().messages[ids.userId]?.attachments ?? []).map((a) => [a.id, a.previewUrl]),
                );
                rekey(chatId, ids.userId, real.id, {
                  createdAt: real.createdAt,
                  skill: real.skill,
                  attachments: real.attachments.map((a) => ({
                    ...a,
                    ...(previews.get(a.id) ? { previewUrl: previews.get(a.id) } : {}),
                  })),
                });
              } else if (!get().messages[real.id]) {
                set((s) => ({ messages: { ...s.messages, [real.id]: real } }));
              }
              // The backend has given a new chat its provisional title by now.
              void refreshChatList();
              break;
            }
            case "message_start": {
              if (replyId && replyId !== ev.message_id && get().messages[replyId]) {
                rekey(chatId, replyId, ev.message_id, {
                  parentId: ev.parent_id,
                  ...(ev.created_at ? { createdAt: ev.created_at } : {}),
                });
              } else if (get().messages[ev.message_id]) {
                // Re-attached after a reload: the stream replays from the start.
                patchMsg(chatId, ev.message_id, () => ({
                  content: "",
                  reasoning: "",
                  rounds: [],
                  status: "streaming",
                  promptProgress: undefined,
                  thinkStartedAt: undefined,
                  thinkMs: undefined,
                }));
              } else {
                const m = {
                  ...placeholder(ev.parent_id, ev.model),
                  createdAt: ev.created_at ?? nowIso(),
                };
                set((s) => ({
                  messages: { ...s.messages, [ev.message_id]: { ...m, id: ev.message_id } },
                }));
              }
              replyId = ev.message_id;
              set({ leafId: ev.message_id });
              if (stopRequested) void stopChat(chatId).catch(() => ctrl.abort());
              break;
            }
            case "reasoning_delta":
              pendingReasoning += ev.text;
              schedule();
              break;
            case "content_delta":
              pendingContent += ev.text;
              schedule();
              break;
            case "tool_call": {
              flush();
              if (!replyId) break;
              const call: ToolCall = {
                id: ev.call_id,
                name: ev.name,
                arguments: ev.arguments,
                status: "running",
              };
              patchMsg(chatId, replyId, (m) => {
                const rounds = [...m.rounds];
                if (rounds.length <= ev.round) {
                  // The first call of a round: the text so far belongs to this round.
                  const thinkMs =
                    ev.think_ms ??
                    m.thinkMs ??
                    (m.thinkStartedAt !== undefined ? Date.now() - m.thinkStartedAt : undefined);
                  rounds.push({
                    content: m.content,
                    reasoning: m.reasoning,
                    ...(thinkMs !== undefined ? { thinkMs } : {}),
                    calls: [],
                  });
                  const last = rounds[rounds.length - 1]!;
                  rounds[rounds.length - 1] = { ...last, calls: [call] };
                  return {
                    rounds,
                    content: "",
                    reasoning: "",
                    promptProgress: undefined,
                    thinkStartedAt: undefined,
                    thinkMs: undefined,
                  };
                }
                const last = rounds[rounds.length - 1]!;
                rounds[rounds.length - 1] = { ...last, calls: [...last.calls, call] };
                return { rounds };
              });
              break;
            }
            case "tool_status":
              if (replyId) {
                patchCall(chatId, replyId, ev.call_id, () => ({
                  status: ev.status,
                  startedAt: ev.started_at,
                  ...(ev.arguments !== undefined ? { arguments: ev.arguments } : {}),
                  ...(ev.meta !== undefined ? { meta: ev.meta } : {}),
                }));
              }
              break;
            case "tool_progress":
              if (replyId) patchCall(chatId, replyId, ev.call_id, () => ({ meta: ev.meta }));
              break;
            case "tool_result":
              if (replyId) {
                patchCall(chatId, replyId, ev.call_id, () => ({
                  status: ev.status ?? (ev.ok ? "done" : "error"),
                  ok: ev.ok,
                  summary: ev.summary,
                  meta: ev.meta,
                  durationMs: ev.duration_ms,
                  cached: ev.cached,
                }));
              }
              break;
            case "usage":
              if (replyId) {
                const usage: Usage = {
                  prompt_tokens: ev.prompt_tokens,
                  completion_tokens: ev.completion_tokens,
                  tok_per_s: ev.tok_per_s,
                  context_tokens: ev.context_tokens ?? null,
                };
                patchMsg(chatId, replyId, () => ({ usage }));
              }
              break;
            case "done":
              finish({
                status: ev.finish_reason === "cancelled" ? "stopped" : "done",
                finishReason: ev.finish_reason,
                ...(ev.think_ms != null ? { thinkMs: ev.think_ms } : {}),
              });
              // The title (if any) may still follow; the reply itself is over.
              if (controller === ctrl) set({ streaming: false });
              break;
            case "prompt_progress":
              if (replyId) {
                patchMsg(chatId, replyId, () => ({ promptProgress: ev.processed / ev.total }));
              }
              break;
            case "context_trimmed":
              if (replyId) patchMsg(chatId, replyId, () => ({ contextTrimmed: ev.count }));
              break;
            case "error":
              finish({ status: "error", error: ev.message });
              if (controller === ctrl) set({ streaming: false });
              break;
            case "title":
              applyTitle(ev.chat_id, ev.title);
              break;
          }
        }
        // Stream ended without `done` or `error` (server or proxy cut it off).
        flush();
        if (replyId) {
          patchMsg(chatId, replyId, (m) =>
            m.status === "streaming" ? { status: "error", error: "The reply was cut off" } : {},
          );
        }
      } catch (e) {
        if (ctrl.signal.aborted) {
          // Left the chat (the reply goes on and is saved), or a stop that couldn't reach the
          // backend.
          if (stopRequested) finish({ status: "stopped" });
        } else {
          const error = e instanceof Error ? e.message : String(e);
          if (replyId) finish({ status: "error", error });
        }
      } finally {
        if (controller === ctrl) {
          controller = null;
          set({ streaming: false });
        }
        void refreshChatList();
        // Left right after sending: the backend may not have had the reply running yet.
        if (ctrl.signal.aborted && !isOpen(chatId)) setTimeout(() => void refreshChatList(), 1500);
      }
    }

    function applyTitle(chatId: string, title: string) {
      if (isOpen(chatId)) set((s) => ({ chat: s.chat ? { ...s.chat, title } : s.chat }));
      queryClient.setQueriesData<{ id: string; title: string }[]>({ queryKey: chatsKey }, (list) =>
        list?.map((c) => (c.id === chatId ? { ...c, title } : c)),
      );
    }

    /** Create the chat on the backend if this is its first message. */
    async function ensureChat(selection: Selection): Promise<ChatMeta> {
      const existing = get().chat;
      if (existing) return existing;
      const { temporary, draft } = get();
      const about = passage?.();
      const chat = await createChat({
        temporary,
        ...(about
          ? { side: { chat_id: about.chatId, message_id: about.messageId, quote: about.quote } }
          : {}),
        endpoint_id: selection.endpointId,
        model_id: selection.modelId,
        ...(draft.system_prompt !== null ? { system_prompt: draft.system_prompt } : {}),
        ...(Object.keys(draft.params).length ? { params: draft.params } : {}),
        ...(draft.tools ? { tools: draft.tools } : {}),
        ...(draft.skills ? { skills: draft.skills } : {}),
        ...(draft.work_dir && !temporary && !about ? { work_dir: draft.work_dir } : {}),
      });
      if (closed) {
        discard(chat);
        throw new Error("Closed");
      }
      set({ chat, draft: emptyDraft(), prefill: null });
      if (!chat.temporary) {
        useUi.getState().navigate({ view: "chat", chatId: chat.id });
        void refreshChatList();
      }
      return chat;
    }

    function leave() {
      controller?.abort();
      controller = null;
      discard(get().chat);
      closed = !!passage;
    }

    return {
      ...blank(),
      temporary: false,

      async open(chatId) {
        if (get().chat?.id === chatId) return;
        leave();
        set({ ...blank(), loading: true, temporary: false, chat: null });
        try {
          const full = await getChat(chatId);
          const { messages: serverMessages, generating, ...chat } = full;
          const messages: Record<string, Msg> = {};
          for (const m of serverMessages) {
            const msg = fromServer(m);
            if (msg) messages[msg.id] = msg;
          }
          set({ chat, messages, leafId: chat.active_leaf_id, loading: false });
          if (chat.endpoint_id && chat.model_id) {
            useSelection
              .getState()
              .select({ endpointId: chat.endpoint_id, modelId: chat.model_id });
          }
          if (generating) void run({ kind: "attach", chatId }, {});
        } catch (e) {
          set({ loading: false, loadError: e instanceof Error ? e.message : String(e) });
        }
      },

      newChat(opts) {
        leave();
        set({
          ...blank(),
          temporary: opts?.temporary ?? false,
          prefill: opts?.prefill ?? null,
          draft: opts?.draft ?? emptyDraft(),
        });
      },

      setTemporary(on) {
        // A temporary chat keeps nothing on disk, so it can't work in a folder.
        if (!get().chat)
          set((s) => ({ temporary: on, draft: on ? { ...s.draft, work_dir: null } : s.draft }));
      },

      async send(text, selection, files = []) {
        const content = text.trim();
        if ((!content && files.length === 0) || get().streaming) return;
        const user: Msg = {
          id: tempId(),
          parentId: get().leafId,
          role: "user",
          content,
          reasoning: "",
          model: null,
          status: "done",
          createdAt: nowIso(),
          rounds: [],
          attachments: files.map((f) => ({
            type: "attachment",
            id: f.key,
            name: f.name,
            mime: f.mime,
            size: f.size,
            ...(f.previewUrl ? { previewUrl: f.previewUrl } : {}),
          })),
        };
        const reply = placeholder(user.id, selection.modelId);
        addMsgs(user, reply);
        set({ streaming: true });
        let chat: ChatMeta;
        const attachmentIds: string[] = [];
        try {
          chat = await ensureChat(selection);
          // Upload, then point the optimistic message's files at the stored ones.
          for (const f of files) {
            const meta = await uploadAttachment(chat.id, {
              name: f.name,
              mime: f.mime,
              data: f.data,
            });
            attachmentIds.push(meta.id);
            patchMsg(chat.id, user.id, (m) => ({
              attachments: m.attachments.map((a) => (a.id === f.key ? { ...a, ...meta } : a)),
            }));
          }
        } catch (e) {
          set({ streaming: false });
          set((s) => ({
            messages: {
              ...s.messages,
              [reply.id]: {
                ...reply,
                status: "error",
                error: e instanceof Error ? e.message : String(e),
              },
            },
          }));
          return;
        }
        await run(
          {
            kind: "send",
            chatId: chat.id,
            content,
            attachments: attachmentIds,
            parentId: user.parentId,
            endpointId: selection.endpointId,
            model: selection.modelId,
          },
          { userId: user.id, replyId: reply.id },
        );
      },

      async edit(messageId, text, selection) {
        const content = text.trim();
        const { chat, messages, streaming } = get();
        const original = messages[messageId];
        if ((!content && original?.attachments.length === 0) || !chat || streaming || !original) {
          return;
        }
        // The edited message keeps its files.
        const user: Msg = {
          ...original,
          id: tempId(),
          content,
          createdAt: nowIso(),
          skill: undefined, // the backend finds it again in the new text
        };
        const reply = placeholder(user.id, selection.modelId);
        addMsgs(user, reply);
        await run(
          {
            kind: "send",
            chatId: chat.id,
            content,
            attachments: original.attachments.map((a) => a.id),
            parentId: original.parentId,
            endpointId: selection.endpointId,
            model: selection.modelId,
          },
          { userId: user.id, replyId: reply.id },
        );
      },

      async regenerate(messageId, selection, once = false) {
        const { chat, messages, streaming } = get();
        const target = messages[messageId];
        if (!chat || streaming || !target) return;
        const parentId = target.role === "assistant" ? target.parentId : target.id;
        const reply = placeholder(parentId, selection.modelId);
        addMsgs(reply);
        await run(
          {
            kind: "regenerate",
            chatId: chat.id,
            messageId,
            endpointId: selection.endpointId,
            model: selection.modelId,
            once,
          },
          { replyId: reply.id },
        );
      },

      switchBranch(messageId, dir) {
        const { chat, messages, streaming } = get();
        if (!chat || streaming) return;
        const { list, index } = siblingsOf(messages, messageId);
        const target = list[index + dir];
        if (!target) return;
        const leafId = newestLeaf(messages, target.id);
        set({ leafId });
        if (!leafId.startsWith("tmp-")) {
          void updateChat(chat.id, { active_leaf_id: leafId }).catch(() => {});
        }
      },

      stop() {
        const chat = get().chat;
        if (!chat || !get().streaming) return;
        stopRequested = true;
        // The backend saves what was written so far and ends the stream with `done: cancelled`.
        void stopChat(chat.id).catch(() => controller?.abort());
      },

      async answerTool(callId, approve, always = false) {
        const chat = get().chat;
        if (!chat) return;
        const leaf = get().leafId;
        // Shown at once; the stream confirms with tool_status / tool_result.
        if (leaf) {
          patchCall(chat.id, leaf, callId, () =>
            approve ? { status: "running", startedAt: Date.now() } : { status: "skipped" },
          );
        }
        try {
          const { tool } = await answerToolCall(chat.id, callId, approve, always);
          if (always && isOpen(chat.id)) {
            set((s) =>
              s.chat && !s.chat.allow_tools.includes(tool)
                ? { chat: { ...s.chat, allow_tools: [...s.chat.allow_tools, tool] } }
                : {},
            );
          }
        } catch {
          // Couldn't answer: show the buttons again while the reply still runs.
          if (leaf && get().messages[leaf]?.status === "streaming") {
            patchCall(chat.id, leaf, callId, (c) =>
              c.status === "running" || c.status === "skipped" ? { status: "needs_approval" } : {},
            );
          }
        }
      },

      async answerQuestion(callId, answer) {
        const chat = get().chat;
        if (!chat) return false;
        // The card keeps its buttons until the stream confirms, so a failure loses nothing typed.
        try {
          await answerToolCall(chat.id, callId, answer !== null, false, answer ?? undefined);
          return true;
        } catch {
          return false;
        }
      },

      async undo(messageId, replies) {
        const chat = get().chat;
        if (!chat) return;
        const { undone } = await undoReply(chat.id, messageId, replies);
        for (const id of undone) patchMsg(chat.id, id, () => ({ undone: true }));
      },

      async update(patch) {
        const chat = get().chat;
        if (!chat) {
          set((s) => ({
            draft: {
              system_prompt:
                patch.system_prompt !== undefined ? patch.system_prompt : s.draft.system_prompt,
              params: patch.params !== undefined ? (patch.params ?? {}) : s.draft.params,
              tools: patch.tools !== undefined ? patch.tools : s.draft.tools,
              skills: patch.skills !== undefined ? patch.skills : s.draft.skills,
              work_dir: patch.work_dir !== undefined ? patch.work_dir : s.draft.work_dir,
            },
            ...(patch.work_dir ? { temporary: false } : {}),
          }));
          return;
        }
        const updated = await updateChat(chat.id, patch);
        if (isOpen(chat.id)) set({ chat: updated });
        if (patch.title !== undefined) applyTitle(chat.id, updated.title);
      },

      async keep() {
        const chat = get().chat;
        if (!chat?.temporary) return;
        const kept = await keepChat(chat.id);
        if (!isOpen(chat.id)) return;
        set({ chat: kept, temporary: false });
        useUi.getState().navigate({ view: "chat", chatId: kept.id }, { replace: true });
        void refreshChatList();
      },

      dropIfOpen(chatIds) {
        const chat = get().chat;
        if (chat && chatIds.includes(chat.id)) {
          controller?.abort();
          controller = null;
          set({ ...blank(), temporary: false });
        }
      },
    };
  };

/** The open chat. */
export const useChat = create<ChatState>()(chatState());

export type ChatStore = StoreApi<ChatState>;

/** A side chat. It's over after `newChat()`, which deletes it. */
export const createSideChat = (passage: () => Passage, draft: Draft): ChatStore => {
  const store = createStore<ChatState>()(chatState(passage));
  store.setState({ draft });
  return store;
};

/** The chat that components show: the open one, or a side chat inside its popup. */
export const ChatContext = createContext<ChatStore>(useChat);
export const useChatStore = () => useContext(ChatContext);
export const useThisChat = <T>(selector: (s: ChatState) => T): T =>
  useStore(useChatStore(), selector);

/** The messages on the active path, root first. */
export const selectPath = (s: Pick<ChatState, "messages" | "leafId">) =>
  pathTo(s.messages, s.leafId);

if (typeof window !== "undefined") {
  // Closing or reloading the tab ends a temporary chat.
  window.addEventListener("pagehide", () => {
    const chat = useChat.getState().chat;
    if (chat?.temporary) {
      void fetch(`/api/chats/${chat.id}`, { method: "DELETE", keepalive: true }).catch(() => {});
    }
  });
}
