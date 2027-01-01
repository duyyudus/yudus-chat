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
import { nothing, type Typed } from "@/features/composer/attach";
import {
  checkFolder,
  createChat,
  discardChat,
  getChat,
  keepChat,
  stopChat,
  withdraw,
  updateChat,
  uploadAttachment,
  type AttachmentMeta,
  type ChatFull,
  type ChatMeta,
  type ChatPatch,
  type Params,
  type ServerMessage,
  type ServerRound,
  type ToolCallStatus,
  type ToolSwitches,
  ApiError,
  answerToolCall,
  isNotSaved,
  isRefusal,
  undoReply,
  bookmarkMessage,
  type Compaction,
  type ToolInfo,
} from "@/lib/api";
import { streamChat, type ChatEvent, type StreamRequest, type Usage } from "@/lib/chatStream";
import type { PendingFile } from "@/lib/files";
import { chatsKey, queryClient, refreshChatList, toolsKey } from "@/lib/queryClient";
import { defaultsOf, permissions, toolOf, type Answer } from "./permissions";
import { within } from "@/lib/within";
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
  /** The open question about it, while it needs approval. */
  approvalId?: string;
  /** What "Always allow" answers, if that isn't just the question. */
  alwaysId?: string;
  /** When it started running (ms since 1970), while it runs. */
  startedAt?: number;
  durationMs?: number;
  cached?: boolean;
}

/** A file on a user message. `preview` shows an image until it is stored. */
export interface Attached extends AttachmentMeta {
  preview?: Blob;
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
  /** Nobody knows how it went on: the backend couldn't be reached. It can be asked again. */
  unsure?: boolean;
  finishReason?: string;
  usage?: Usage;
  /** How long the whole reply took, tools and waiting for the user included. */
  durationMs?: number;
  /** Older tool results left out of the request to fit the context. */
  contextTrimmed?: number;
  /** What the model has of the older conversation from this reply on, instead of all of it. */
  compacted?: Compaction;
  /** The model is summing up the older conversation. */
  compacting?: boolean;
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
  /** A user message marked in the navigation rail. */
  bookmarked?: boolean;
  /** Copied from another chat: its file changes can only be undone there. */
  forked?: boolean;
  /** The picked folder a reply worked in, "" for the chat's own; not known for older ones. */
  folder?: string;
}

export interface Draft {
  system_prompt: string | null;
  params: Params;
  tools: ToolSwitches | null;
  /** Skills switched on or off for this chat; others follow Settings. */
  skills?: ToolSwitches | null;
  /** Tools that run without asking; a side chat without a list has its main chat's. */
  allow_tools?: string[];
  /** The folder to work in, as the user gave it; a temporary chat can't have one. */
  work_dir?: string | null;
}

/** Those a chat saves as a whole; who may run without asking changes tool by tool. */
type Settings = Omit<Draft, "allow_tools">;

export interface ChatState {
  /** Null until the first message creates the chat on the backend. */
  chat: ChatMeta | null;
  messages: Record<string, Msg>;
  leafId: string | null;
  streaming: boolean;
  /** Stop was asked for, but something the reply started is still being finished. */
  stopping: boolean;
  /** The backend didn't answer when asked to stop, so the reply may go on. */
  stopFailed: boolean;
  /** The reply being written is on another branch than the one the user went to. */
  aside: boolean;
  loading: boolean;
  loadError: string | null;
  /** New-chat screen: start the next chat as a temporary one. */
  temporary: boolean;
  /** Chat settings picked before the chat exists. */
  draft: Draft;
  /** Text the new chat's message box starts with ("Continue in a new chat"). */
  prefill: string | null;
  /** What is in the message box. Kept here, as the box moves on the page once a chat begins. */
  typed: Typed;
  /** Another number after each move to another chat; not when a new chat is made on the backend. */
  place: number;
  /** A message stopped before it was sent, for the message box to take back. */
  unsent: Unsent | null;
  /** A message wasn't sent, as it isn't known yet what became of one before it. */
  held: boolean;
  /** The temporary chat is being kept. "unsure": an answer to that was lost, so it may be saved. */
  keepState: "asked" | "unsure" | null;
  /** Tools that may run without asking: it isn't known (yet) what became of allowing them. */
  maybeAllowed: string[];
  /** Why the last change of what tools may do didn't work. */
  permissionErr: string | null;
  /** Why a new chat can't work in the folder of its draft. */
  folderErr: string | null;
  /** Settings that the backend doesn't have (yet). `chat` has them as the user chose. No reply
   *  begins before they are saved. `folder`: it is one of them. */
  unsaved: { saving: boolean; error: string | null; folder?: true } | null;
  /** What became of the user's answers to tool calls, by question (`approvalId`). */
  answers: Record<string, Answer>;

  open: (chatId: string) => Promise<void>;
  newChat: (opts?: { temporary?: boolean; prefill?: string; draft?: Draft }) => void;
  setTemporary: (on: boolean) => void;
  send: (text: string, selection: Selection, files?: PendingFile[]) => Promise<void>;
  /** Change what is in the message box, unless the user has left `place`. */
  type: (place: number, change: (typed: Typed) => Typed) => void;
  /** `unsent`, once. */
  takeUnsent: () => Unsent | null;
  edit: (messageId: string, text: string, selection: Selection) => Promise<void>;
  /** `once`: use this model for this reply only; the chat keeps its own. */
  regenerate: (messageId: string, selection: Selection, once?: boolean) => Promise<void>;
  switchBranch: (messageId: string, dir: -1 | 1) => void;
  stop: () => void;
  /** Find out what became of a reply that is `unsure`. */
  reconnect: () => void;
  /** Run or skip a tool call that waits for approval; `always` allows the tool in this chat. */
  answerTool: (
    callId: string,
    approve: boolean,
    always?: boolean,
    settled?: boolean,
  ) => Promise<void>;
  /** Answer the model's question (the question tool), or skip it with null. */
  answerQuestion: (callId: string, answer: string | null) => Promise<void>;
  /** Undo a reply's file changes, and what else is in the plan the user was shown (`token`). */
  undo: (messageId: string, token: string, keep: boolean) => Promise<void>;
  /** Mark a user message in the navigation rail, or unmark it. Throws if it wasn't saved. */
  bookmark: (messageId: string, on: boolean) => Promise<void>;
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
      | "ask_tools"
      | "permit_tools"
      | "pinned"
      | "work_dir"
    >,
  ) => Promise<void>;
  dropPermissionErr: () => void;
  /** Try to save the `unsaved` settings again, or go back to what the backend has. */
  retrySettings: (discard?: boolean) => void;
  /** Wait until the chat's settings are saved as chosen. Fails if they can't be. */
  settingsSaved: (chatId: string) => Promise<void>;
  /** Work in another folder; null or empty: the chat's own. */
  setFolder: (path: string | null) => void;
  keep: () => Promise<void>;
  /** Forget the open chat without touching the backend (it was deleted elsewhere). */
  dropIfOpen: (chatIds: string[]) => void;
}

export interface Unsent {
  text: string;
  files: PendingFile[];
  /** It replaces a message that the backend has: what it follows, and that one's files. */
  edit?: { parentId: string | null; attachments: Attached[] };
}

/** Settings of a chat that the user changed, until the backend has them. */
interface Owed {
  patch: Partial<Settings>;
  /** The requests under way, until they are over. */
  saving: Promise<void> | null;
  error: string | null;
}
/** Numbers the changes, so that one that comes late can't undo a newer one. */
const editor = crypto.randomUUID();
let edits = 0;
/** Those of permissions are numbered apart: a setting saved later doesn't make one come too late. */
const permitter = `${editor}/tools`;
/** What stands between a message and its chat. */
class NotSaved extends Error {}
const isSetting = (key: string) =>
  ["system_prompt", "params", "tools", "skills", "work_dir"].includes(key);

/** What a new chat's tools may do, as far as the tools are known. */
const defaults = () =>
  defaultsOf(
    queryClient.getQueriesData<ToolInfo[]>({ queryKey: toolsKey }).findLast(([, t]) => t)?.[1] ??
      [],
  );

const emptyDraft = (): Draft => ({ system_prompt: null, params: {}, tools: null });

const blank = () => ({
  chat: null,
  messages: {},
  leafId: null,
  streaming: false,
  stopping: false,
  stopFailed: false,
  aside: false,
  loading: false,
  loadError: null,
  draft: emptyDraft(),
  prefill: null,
  typed: nothing(),
  unsaved: null,
  folderErr: null,
  unsent: null,
  held: false,
  keepState: null,
  maybeAllowed: [],
  permissionErr: null,
});

/** A passage of a chat, and the message it is from. Without a quote: just going on from there. */
export interface Passage {
  chatId: string;
  messageId: string;
  quote: string;
}

const tempId = () => `tmp-${crypto.randomUUID()}`;
/** Whether a message has an id of ours: the backend doesn't have it (yet). */
const isTemp = (id: string) => id.startsWith("tmp-");
/** The id the backend is to give a message that has this one until then. */
const realId = (temp: string) => temp.slice(4).replaceAll("-", "");
const nowIso = () => new Date().toISOString();

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

const nextFrame: (cb: () => void) => void =
  typeof requestAnimationFrame === "function"
    ? (cb) => requestAnimationFrame(cb)
    : (cb) => setTimeout(cb, 16);

/** Not over yet: waiting for its turn or for the user, or running. */
export const isPending = (c: ToolCall) =>
  c.status === "queued" || c.status === "running" || c.status === "needs_approval";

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
  if (s.compaction) {
    const { summary, before, after } = s.compaction;
    msg.compacted = { summary, before, after };
  }
  if (s.undone) msg.undone = true;
  if (s.bookmarked) msg.bookmarked = true;
  if (s.forked) msg.forked = true;
  if (s.folder !== undefined) msg.folder = s.folder;
  if (s.think_ms != null) msg.thinkMs = s.think_ms;
  if (s.duration_ms != null) msg.durationMs = s.duration_ms;
  if (s.completion_tokens != null || s.tok_per_s != null) {
    msg.usage = {
      prompt_tokens: s.prompt_tokens ?? null,
      completion_tokens: s.completion_tokens ?? null,
      tok_per_s: s.tok_per_s ?? null,
      context_tokens: s.context_tokens ?? null,
      context_parts: s.context_parts ?? null,
    };
  }
  return msg;
}

/** Temporary chats being kept: nobody knows yet that they are saved. */
const keeping = new Set<string>();
/** How often that was asked for. */
let attempts = 0;

/** Remove a temporary chat from the backend (fire and forget). */
function discard(chat: ChatMeta | null, keepalive = false) {
  if (chat?.temporary && !keeping.has(chat.id)) {
    void discardChat(chat.id, keepalive).catch(() => {});
  }
}

/** The siblings of a message (itself included), oldest first, and its position among them. */
export function siblingsOf(messages: Record<string, Msg>, id: string) {
  const msg = messages[id];
  if (!msg) return { list: [] as Msg[], index: -1 };
  const list = childrenIndex(messages).get(msg.parentId ?? "") ?? [];
  return { list, index: list.findIndex((m) => m.id === id) };
}

/** `m` with `fn` applied to one of its tool calls. */
const patchedCall = (
  m: Msg,
  callId: string,
  fn: (c: ToolCall) => Partial<ToolCall>,
): Partial<Msg> => ({
  rounds: m.rounds.map((r) =>
    r.calls.some((c) => c.id === callId)
      ? { ...r, calls: r.calls.map((c) => (c.id === callId ? { ...c, ...fn(c) } : c)) }
      : r,
  ),
});

/** Whether `m` has less of a reply than `old`. */
function isBehind(m: Msg, old: Msg): boolean {
  if (m.rounds.length !== old.rounds.length) return m.rounds.length < old.rounds.length;
  // A call counts for more once it runs, and again once it is over.
  const far = (c: ToolCall) => (c.status === "queued" ? 1 : isPending(c) ? 2 : 3);
  const calls = (x: Msg) => x.rounds.flatMap((r) => r.calls).reduce((n, c) => n + far(c), 0);
  if (calls(m) !== calls(old)) return calls(m) < calls(old);
  return m.content.length + m.reasoning.length < old.content.length + old.reasoning.length;
}

/** What a stream broke off from. */
interface Lost {
  chatId: string;
  /** The reply, if its id was known by then (`named`), else what was sent. */
  id: string;
  named: boolean;
  /** What was sent may be there or not, or a reply to it: what comes next has no parent yet. */
  adrift?: boolean;
  /** What to give back if it doesn't, once the chat was left. */
  back?: Sent;
  /** The same if the user pressed Stop, while the chat is still open. Kept until it is known. */
  draft?: Sent;
  /** Stop was pressed; `owed`: and didn't get there. */
  stop?: "asked" | "owed";
  /** The backend has another reply, or this one already. */
  conflict?: boolean;
  why: string;
}

interface Returned {
  n: number;
  chatId: string;
  message: Unsent;
  /** Its id, while it isn't known whether the backend has it after all. */
  unsure?: string;
  /** That is being found out. */
  asked?: boolean;
  /** It was written in the chat that is open: it doesn't wait for others. */
  now?: boolean;
}

/** What was sent, with its number. */
interface Sent extends Unsent {
  n: number;
  /** The last message on screen before it. */
  from?: string | null;
}

/** A chat without its messages and what is written in it. */
const settingsIn = (full: ChatFull): ChatMeta => {
  const chat: ChatMeta & Partial<ChatFull> = { ...full };
  delete chat.messages;
  delete chat.generating;
  delete chat.generating_id;
  delete chat.generating_for;
  delete chat.preparing;
  return chat;
};

const isEmpty = (m: Unsent) => !m.text.trim() && m.files.length === 0 && !m.edit;

const asOne = (list: Returned[]): Unsent => ({
  text: list
    .map((r) => r.message.text)
    .filter((t) => t.trim())
    .join("\n\n"),
  files: list.flatMap((r) => r.message.files),
});

/** One chat's state. `passage` makes it a side chat about that passage. */
const chatState =
  (passage?: Passage): StateCreator<ChatState> =>
  (set, get) => {
    let controller: AbortController | null = null;
    /** The end of the branch the user went to in this chat, which a refresh leaves alone. */
    let chosen: string | null = null;
    /** Choices being saved, by chat: one at a time, so that the last one stays. `leafId`: what
     *  it is, or null once a newer message counts. */
    const saves = new Map<string, { leafId: string | null; done: Promise<unknown> }>();
    /** Bookmarks being saved, by message: the latest click, what the backend has as far as is
     *  known, and the end of the requests so far. */
    const marking = new Map<string, { n: number; saved: boolean; done: Promise<void> }>();
    /** How often in a row a reply couldn't be followed to its end. */
    let misses = { id: "", n: 0 };
    /** What a stream broke off from, and nobody could tell what became of it. */
    let open: Lost | null = null;
    /** That is being found out. */
    let asking = false;
    /** Stops following the reply because its chat is left. */
    let letGo: (() => void) | null = null;
    /** Stops the reply that is being followed. */
    let halt: (() => void) | null = null;
    /** Whether the stream being followed is of the reply `id`, or of what was sent as `id`. */
    const nobody = () => false;
    let follows: (id: string) => boolean = nobody;
    /** Counts what the user does in a chat, so that a slow refresh can tell it is out of date. */
    let turn = 0;
    /** Chats with messages this view doesn't show yet. */
    const due = new Set<string>();
    /** The view that is being brought up to date. */
    let refreshing: object | null = null;
    /** The view of a chat in which a reply is being prepared: it is loaded again soon. */
    let coming: object | null = null;
    /** A message on its way: its chat is being made or its files uploaded. */
    let sending: AbortController | null = null;
    /** What is on screen: another object after each move to another chat. Work that began in one
     *  view and ends in another must leave the new one alone. */
    let view = {};
    let places = 0;
    /** The chat being made. Stop doesn't end that: the next message sent from there goes to it,
     *  if it is to be a chat with the same `settings`. */
    interface Making {
      id: string;
      from: object;
      settings: string;
      /** A message waits for it. */
      wanted: boolean;
      chat: Promise<ChatMeta>;
      /** Settings changed since it was asked for. */
      changed: () => Partial<Settings>;
    }
    let making: Making | null = null;
    /** What a chat made now would be like. */
    const newSettings = () => {
      const { temporary, draft } = get();
      if (passage) {
        // All of them, defaults too: what isn't given is taken from the main chat.
        const { system_prompt, params, tools, skills, allow_tools } = draft;
        const side = {
          chat_id: passage.chatId,
          message_id: passage.messageId,
          quote: passage.quote,
        };
        const settings = { system_prompt, params, tools, skills };
        return { temporary, side, ...settings, ...(allow_tools ? { allow_tools } : {}) };
      }
      return {
        temporary,
        ...(draft.system_prompt !== null ? { system_prompt: draft.system_prompt } : {}),
        ...(Object.keys(draft.params).length ? { params: draft.params } : {}),
        ...(draft.tools ? { tools: draft.tools } : {}),
        ...(draft.skills ? { skills: draft.skills } : {}),
        ...(draft.allow_tools ? { allow_tools: draft.allow_tools } : {}),
        ...(draft.work_dir && !temporary ? { work_dir: draft.work_dir } : {}),
      };
    };
    const alike = () =>
      making?.from === view && making.settings === JSON.stringify(newSettings()) ? making : null;
    /** Messages on their way to the backend, by number: the view they were sent from, and their
     *  chat, which may be yet to be made. */
    const underway = new Map<number, { from: object; chatId: string }>();
    let sends = 0;
    const publish = () => {
      const chatId = get().chat?.id;
      const maybeAllowed = chatId ? permissions.maybe(chatId) : [];
      const late = chatId ? owed.get(chatId) : undefined;
      const folder = late && "work_dir" in late.patch ? { folder: true as const } : {};
      const unsaved = late ? { saving: !!late.saving, error: late.error, ...folder } : null;
      set({ answers: permissions.answers(), maybeAllowed, unsaved });
    };
    const owed = new Map<string, Owed>();
    /** The chat with the settings that are still to be saved. */
    const asChosen = (chat: ChatMeta) => ({ ...chat, ...owed.get(chat.id)?.patch }) as ChatMeta;
    const owe = (chatId: string, patch: Partial<Settings>) => {
      if (!Object.keys(patch).length) return;
      const late = owed.get(chatId) ?? { patch: {}, saving: null, error: null };
      late.patch = { ...late.patch, ...patch };
      owed.set(chatId, late);
    };
    /** Change a chat's settings. Asked again if there is no answer, which does no harm. */
    const change = async (
      chatId: string,
      patch: Partial<Settings>,
    ): Promise<[ChatMeta, number]> => {
      for (let n = 1; ; n++) {
        const asked = permissions.now();
        const numbered = { ...patch, edit: { by: editor, n: ++edits } };
        try {
          return [await within(15_000, (s) => updateChat(chatId, numbered, s)), asked];
        } catch (e) {
          if (e instanceof ApiError || n === 2) throw e;
          await sleep(1000);
        }
      }
    };
    /** Save them, one request after the other; or go back to what is saved. An error is shown. */
    const saveOwed = (chatId: string, back = false): Promise<void> => {
      const late = owed.get(chatId);
      if (!late) return Promise.resolve();
      if (late.saving) return late.saving;
      const save = async () => {
        try {
          while (owed.get(chatId) === late) {
            const all: Partial<Settings> = { ...late.patch };
            // Going back also asks: it numbers a change, so that no older one can come after it.
            const [said, asked] = await change(chatId, back ? {} : all);
            back = false;
            // Unless it was changed again meanwhile. The backend may write it another way.
            const left = Object.entries(late.patch).filter(
              ([k, v]) => v !== all[k as keyof Settings],
            );
            late.patch = Object.fromEntries(left);
            late.error = null;
            if (!left.length) owed.delete(chatId);
            learn(said, asked);
          }
        } catch (e) {
          late.error = e instanceof ApiError ? e.message : "No answer";
          if (e instanceof ApiError && e.status === 404) owed.delete(chatId); // the chat is gone
        } finally {
          late.saving = null;
          publish();
        }
      };
      late.saving = save();
      publish();
      return late.saving;
    };
    /** Wait until the chat has its settings as chosen: a reply uses those it has when it begins. */
    const settled = async (chatId: string, stop: AbortSignal) => {
      while (permitting.get(chatId)?.size) {
        try {
          await within(60_000, () => Promise.all(permitting.get(chatId)!), stop);
        } catch (e) {
          if (stop.aborted) throw e;
          throw new NotSaved(e instanceof ApiError ? e.message : "No answer");
        }
      }
      while (owed.has(chatId)) {
        await within(60_000, () => saveOwed(chatId), stop);
        const error = owed.get(chatId)?.error;
        if (error) throw new NotSaved(error);
      }
    };
    /** When each answer was asked for. */
    const readAt = new WeakMap<ChatFull, number>();
    const read = async (chatId: string): Promise<ChatFull> => {
      const at = permissions.now();
      const full = await getChat(chatId);
      readAt.set(full, at);
      return full;
    };
    /** Take a chat's settings, asked for at `asked`. */
    const learn = (said: ChatMeta, asked: number): ChatMeta => {
      const chat = asChosen(permissions.learn(said, asked));
      // The title may have come with the reply since.
      if (isOpen(chat.id)) set((s) => ({ chat: { ...chat, title: s.chat?.title || chat.title } }));
      if (isOpen(chat.id) && !chat.temporary && get().keepState) set({ keepState: null });
      publish();
      return chat;
    };
    /** Changes of what tools may do that are on their way, by chat. */
    const permitting = new Map<string, Set<Promise<void>>>();
    /** A message waits for it, and if it fails the user is told. */
    const permitted = (chatId: string, work: Promise<void>): Promise<void> => {
      const all = permitting.get(chatId) ?? new Set();
      permitting.set(chatId, all.add(work));
      if (isOpen(chatId)) set({ permissionErr: null });
      const over = () => {
        all.delete(work);
        if (!all.size && permitting.get(chatId) === all) permitting.delete(chatId);
      };
      work.then(over, (e: unknown) => {
        over();
        if (!isOpen(chatId)) return;
        const why = e instanceof ApiError ? `Permission not changed: ${e.message}.` : null;
        set({ permissionErr: why ?? "No answer when the permission was changed." });
      });
      return work;
    };
    /** Have tools ask again (null: all). */
    const askFor = async (chatId: string, tools: string[] | null) => {
      permissions.withdraw(chatId, tools);
      const n = ++edits;
      const what = tools ? { ask_tools: tools } : { allow_tools: null };
      const patch = { ...what, edit: { by: permitter, n } };
      const asked = permissions.now();
      try {
        const said = await within(15_000, (signal) => updateChat(chatId, patch, signal));
        permissions.reached(chatId, n);
        learn(said, asked);
      } catch (e) {
        void look(chatId); // it may be saved all the same
        throw e;
      }
    };
    /** Have tools run without asking. If the answer is lost, this may still get there: a later
     *  change sees to it that it can't, and tells what is so. */
    const permit = async (chatId: string, tools: string[]) => {
      const ask = async (names: string[], n: number) => {
        const asked = permissions.now();
        const patch = { permit_tools: names, edit: { by: permitter, n } };
        const said = await within(15_000, (signal) => updateChat(chatId, patch, signal));
        permissions.reached(chatId, n);
        learn(said, asked);
      };
      permissions.withdraw(chatId, tools);
      for (;;) {
        const grant = permissions.grant(chatId, tools, ++edits);
        publish();
        try {
          await ask(tools, grant.n);
          return permissions.drop(grant);
        } catch (e) {
          if (isNotSaved(e)) {
            permissions.drop(grant);
            publish();
            tools = grant.wanted;
            if (!tools.length) return;
            // A change of another tool got there first.
            if (e instanceof ApiError && e.status === 409) continue;
            throw e;
          }
          const settle = async () => {
            while (permissions.isOpen(grant)) {
              try {
                await ask([], ++edits);
              } catch (e) {
                if (e instanceof ApiError && e.status === 404) break; // the chat is gone
                await sleep(5000);
              }
            }
            permissions.drop(grant);
            publish();
          };
          void settle();
          if (!grant.wanted.length) return; // what was chosen since counts
          throw e;
        }
      }
    };
    /** What tools were to do in a chat that was left while it was being made, and those that were
     *  changed in the chat itself since. */
    const leftWith = new Map<string, { allow: string[]; since: string[] }>();
    /** What was chosen while the chat was being made. Its first message waits for it. */
    const catchUpPermissions = (chat: ChatMeta, wanted: string[], except: string[] = []) => {
      const named = [...wanted.map(toolOf), ...except];
      const less = chat.allow_tools.map(toolOf).filter((t) => !named.includes(t));
      const more = wanted.filter(
        (t) => !chat.allow_tools.includes(t) && !except.includes(toolOf(t)),
      );
      // Both at once, so that what is chosen from now on counts over either. In this order: asking
      // is never refused, also if it comes after the other.
      if (less.length) permitted(chat.id, askFor(chat.id, less)).catch(() => {});
      if (more.length) permitted(chat.id, permit(chat.id, more)).catch(() => {});
    };
    const looking = new Set<string>();
    /** Look at a chat's settings again. If it isn't open, that is done when it is. */
    const look = async (chatId: string) => {
      permissions.mark(chatId);
      if (looking.has(chatId)) return;
      looking.add(chatId);
      while (isOpen(chatId) && permissions.isMarked(chatId)) {
        try {
          const full = await within(15_000, () => read(chatId));
          learn(settingsIn(full), readAt.get(full)!);
        } catch (e) {
          if (e instanceof ApiError && e.status === 404) break; // the chat is gone
          await sleep(5000);
        }
      }
      looking.delete(chatId);
    };
    /** The backend may know by now what became of an answer to the call, or to any of the chat. */
    const news = (chatId: string, callId?: string) => {
      if (permissions.isWaiting(chatId, callId)) void look(chatId);
    };
    /** Send an answer to the open question about a call. */
    const answerCall = async (
      callId: string,
      approve: boolean,
      more: { always?: boolean; settled?: boolean; answer?: string } = {},
    ) => {
      const { chat, leafId } = get();
      const call = callOf(leafId, callId);
      if (!chat || !call?.approvalId) return;
      const question = call.approvalId;
      const always = more.always ? (call.alwaysId ?? question) : null;
      const sent = permissions.send({
        chatId: chat.id,
        callId,
        question,
        always,
        // A helper only asks to save its report, which is write_file's permission.
        tool: call.name === "task" ? "write_file" : call.name,
      });
      if (!sent) return;
      publish();
      try {
        const names = always ? { ...more, always_id: always } : more;
        const { chat: now } = await within(15_000, (signal) =>
          answerToolCall(chat.id, leafId, callId, question, approve, names, signal),
        );
        if (now) learn(now, sent.sentAt);
        permissions.accepted(sent);
      } catch (e) {
        const why =
          e instanceof ApiError ? e.message : "Your answer didn't get through. Try again.";
        if (isNotSaved(e)) permissions.refused(sent, why);
        else {
          permissions.lost(sent, why);
          void look(chat.id);
        }
      }
      publish();
    };
    /** Messages that couldn't be sent, or may not have been, until the message box takes them. */
    let returned: Returned[] = [];
    /** The numbers of all that ever were in it: whoever finds out first that a message wasn't sent
     *  gives it back, and nobody does so again. */
    const queued = new Set<number>();
    const queue = (r: Returned) => {
      if (queued.has(r.n)) return;
      queued.add(r.n);
      returned.push(r);
    };
    /** Whether something is on its way to a chat from a view that was left, or may be in it. */
    const pendingIn = (chatId: string) =>
      returned.some((r) => r.chatId === chatId && r.unsure) ||
      [...underway.values()].some((u) => u.chatId === chatId && u.from !== view);
    /** Whether the open chat may have messages that aren't on screen: what is sent now could go
     *  past them, down another branch. */
    const isBehindHere = () => {
      const chatId = get().chat?.id;
      return (
        !!chatId && (pendingIn(chatId) || due.has(chatId) || refreshing === view || coming === view)
      );
    };
    /** Whether nobody can say if what is written in the open chat will be saved. */
    const isUnsettled = () => {
      const chat = get().chat;
      return !!chat?.temporary && keeping.has(chat.id);
    };
    /** What was sent from the view on screen, by the id its message has there until it is sent. */
    let written = new Map<string, Sent>();
    /** Give back what is on screen as not sent, as the chat is being left. Not in a temporary chat:
     *  that is its end. */
    const saveUnsent = () => {
      const { chat, messages, temporary } = get();
      if (!passage && !(chat ? chat.temporary : temporary)) {
        for (const m of Object.values(messages)) {
          const sent = m.role === "assistant" && m.status === "error" && written.get(m.parentId!);
          if (!sent || !messages[m.parentId!]) continue;
          queue({ n: sent.n, chatId: chat?.id ?? "", message: sent });
        }
      }
      written = new Map();
    };
    /** Those of the open chat that can come back, in the order they were sent. While it isn't known
     *  what comes of others they wait, so that they come back in order. */
    const ready = () => {
      const chatId = get().chat?.id ?? "";
      const wait = !!chatId && pendingIn(chatId);
      return returned
        .filter((r) => r.chatId === chatId && !r.unsure && !r.message.edit && (r.now || !wait))
        .sort((a, b) => a.n - b.n);
    };
    /** Show the edits that weren't sent where they were made, to be edited again. */
    const restore = () => {
      const chatId = get().chat?.id;
      if (!chatId || get().streaming) return;
      const back = returned.filter((r) => r.chatId === chatId && !r.unsure && r.message.edit);
      returned = returned.filter((r) => !back.includes(r));
      for (const { message } of back) {
        const { parentId, attachments } = message.edit!;
        const user: Msg = {
          id: tempId(),
          parentId: parentId && get().messages[parentId] ? parentId : null,
          role: "user",
          content: message.text.trim(),
          reasoning: "",
          model: null,
          status: "done",
          createdAt: nowIso(),
          rounds: [],
          attachments,
        };
        written.set(user.id, { ...message, n: ++sends, from: get().leafId });
        const error = "This edit wasn't sent. Edit it to send it again.";
        addMsgs(user, { ...placeholder(user.id, ""), status: "error", error });
      }
    };
    /** Show the message box what it can take. It stays here until then. */
    const offer = () => {
      restore();
      const back = ready();
      if (back.length || get().unsent) set({ unsent: back.length ? asOne(back) : null });
      if (get().held && !isBehindHere() && !isUnsettled()) set({ held: false });
    };
    /** Give back what was written in the open chat. */
    const giveBack = (n: number, message: Unsent) => {
      queue({ n, chatId: get().chat?.id ?? "", message, now: true });
      offer();
    };
    /** A message whose chat was left is sent, or `failed` and comes back; not yet if that is
     *  `unsure`. */
    const settle = (n: number, chatId: string, failed?: Unsent, unsure?: string) => {
      underway.delete(n);
      if (failed && (unsure || !isEmpty(failed))) {
        queue({ n, chatId, message: failed, unsure });
      }
      if (!chatId || !isOpen(chatId)) return;
      offer();
      if (unsure) setTimeout(() => isOpen(chatId) && askAgain(chatId), 5000);
    };
    /** Find out about the chat's messages that are `unsure`. */
    const askAgain = (chatId: string) => {
      for (const r of returned.filter((r) => r.chatId === chatId && r.unsure && !r.asked)) {
        const drop = () => (returned = returned.filter((x) => x !== r));
        if (get().messages[r.unsure!]) {
          drop(); // it's there; if its reply isn't yet, the chat is `coming`
          continue;
        }
        r.asked = true;
        void taken(chatId, r.unsure!).then((has) => {
          r.asked = false;
          if (has === null) {
            setTimeout(() => isOpen(chatId) && askAgain(chatId), 5000);
            return;
          }
          if (!has) r.unsure = undefined;
          if (has || isEmpty(r.message)) drop();
          if (has) arrived(chatId);
          else if (isOpen(chatId)) offer();
        });
      }
    };
    /** Whether the backend has what was sent as `id`; null if it can't be asked. If it doesn't, it
     *  won't take it any more either. */
    async function taken(
      chatId: string,
      id: string,
      wanted: () => boolean = () => true,
    ): Promise<boolean | null> {
      for (let fails = 0; fails < 3 && wanted();) {
        try {
          const late = sleep(10_000).then(() => Promise.reject(new Error("No answer")));
          const { state } = await Promise.race([withdraw(chatId, id), late]);
          if (state !== "preparing") return state === "here";
          fails = 0;
          await sleep(300);
        } catch (e) {
          if (e instanceof ApiError && e.status === 404) return false; // the chat is gone
          fails += 1;
          if (fails < 3) await sleep(300 * (fails + 1));
        }
      }
      return null;
    }
    /** Something came to a chat that may be open without showing it. */
    const arrived = (chatId: string) => {
      due.add(chatId);
      if (isOpen(chatId)) catchUp();
    };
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

    const callOf = (messageId: string | null, callId: string) => {
      const rounds = (messageId && get().messages[messageId]?.rounds) || [];
      return rounds.flatMap((r) => r.calls).find((c) => c.id === callId);
    };

    /** Stream one reply into the open chat. `userId`/`replyId` are optimistic client ids. */
    async function run(
      req: StreamRequest,
      ids: { userId?: string; replyId?: string },
      /** What was written, if it goes back to the message box when it isn't sent. */
      draft?: Sent,
    ): Promise<void> {
      controller?.abort();
      const ctrl = new AbortController();
      controller = ctrl;
      turn += 1;
      const chatId = req.chatId;
      let replyId = ids.replyId ?? null;
      // The reply's id on the backend.
      let started: string | null = req.kind === "attach" ? req.messageId : null;
      follows = (id) =>
        controller === ctrl &&
        // Not by what it replies to: a newer reply may be to the same message.
        (id === started || id === sent || (req.kind === "attach" && id === req.sentAs));
      let heard = false; // anything of it
      let ended = false; // with `done` or `error`
      let lost: string | null = null; // why the stream broke off
      let conflict = false;
      // What the backend has if it took the request.
      let sent = req.kind === "attach" ? null : req.newId;
      const shown = started ? get().messages[started] : undefined;
      /** The reply when the stream begins it again: built here until it has got as far as what is
       *  on screen, which stays until then. */
      let replay: Msg | null = null;
      const patch = (fn: (m: Msg) => Partial<Msg>) => {
        if (!replyId) return;
        if (!replay) return patchMsg(chatId, replyId, fn);
        replay = { ...replay, ...fn(replay) };
        const visible = get().messages[replyId];
        if (!visible || !isBehind(replay, visible)) showReplay();
      };
      const showReplay = () => {
        const m = replay;
        replay = null;
        if (m && replyId) patchMsg(chatId, replyId, () => m);
      };
      const patchOne = (callId: string, fn: (c: ToolCall) => Partial<ToolCall>) =>
        patch((m) => patchedCall(m, callId, fn));
      // Stop was asked for, but didn't get there, or there was nothing to call the reply by.
      let stopOwed = false;
      let stopAsked = false;
      // What nobody may lose sight of if the chat is left. A new version of a reply has nothing to
      // give back.
      const lasts = req.kind !== "attach" && !passage && !get().chat?.temporary;
      const back = lasts ? (draft ?? { n: ++sends, text: "", files: [] }) : undefined;
      let gone = false; // the chat was left before the backend said that it has the message
      letGo = () => {
        const id = started ?? sent;
        if (stopOwed && id) void stopBehind(chatId, id);
        if (back && !heard) {
          gone = true;
          underway.set(back.n, { from: view, chatId });
          setTimeout(() => !heard && ctrl.abort(), 60_000);
        } else ctrl.abort();
      };
      // A reply that runs elsewhere doesn't take the user away from the branch they went to.
      const aside = req.kind === "attach" && chosen !== null;
      if (req.kind !== "attach") {
        chosen = null;
        const save = saves.get(chatId);
        if (save) save.leafId = null;
        open = null;
      }
      let cut = false; // the stream was given up on
      const askToStop = async (id: string) => {
        const over = () => controller !== ctrl || ended;
        let known = false; // it got there
        for (let fails = 0; ;) {
          try {
            const { stopped, stopping } = await stopChat(chatId, id);
            known = true;
            fails = 0;
            // Before the reply began, neither means that it won't.
            if (!stopped && !stopping && started && !over()) set({ stopping: false });
            if (!stopping) break;
          } catch {
            // It may have got there or not. The stream, still followed, will tell.
            fails += 1;
            // Once it got there, one that fails means little; several, that nobody knows.
            if (!known || fails >= 3) {
              if (over()) {
                if (!known && !ended) void stopBehind(chatId, id); // nobody sees that it failed
                return;
              }
              stopOwed = true;
              set({ stopping: false, stopFailed: get().streaming });
              return;
            }
          }
          await sleep(5000); // it is still finishing something
          if (over()) return;
        }
        // It is over. If the stream doesn't say so, something holds it up.
        await sleep(3000);
        if (over()) return;
        cut = true;
        ctrl.abort();
      };
      halt = () => {
        set({ stopping: true, stopFailed: false });
        // The backend knows the reply by what was sent for it, too. Without either it waits: else
        // it could stop another reply.
        const id = started ?? sent;
        stopAsked = true;
        stopOwed = !id;
        if (id) void askToStop(id);
      };
      set({ streaming: true, stopping: false, stopFailed: false, aside });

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
        patch((m) => {
          const now = Date.now();
          const next: Partial<Msg> = { content: m.content + c, reasoning: m.reasoning + r };
          if (r && m.thinkStartedAt === undefined) next.thinkStartedAt = now;
          const began = next.thinkStartedAt ?? m.thinkStartedAt;
          if (c && began !== undefined && m.thinkMs === undefined) next.thinkMs = now - began;
          return next;
        });
      };
      const schedule = () => {
        if (!scheduled) {
          scheduled = true;
          nextFrame(flush);
        }
      };
      const finish = (last: Partial<Msg>) => {
        flush();
        if (!replyId) return;
        patch((m) => ({
          ...last,
          compacting: false,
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
            last.thinkMs ??
            m.thinkMs ??
            (m.thinkStartedAt !== undefined ? Date.now() - m.thinkStartedAt : undefined),
        }));
        showReplay(); // that's all there is
      };

      try {
        for await (const ev of streamChat(req, ctrl.signal) as AsyncGenerator<ChatEvent>) {
          heard = true;
          if (gone) {
            settle(back!.n, chatId);
            arrived(chatId);
            break;
          }
          if (!isOpen(chatId)) break;
          if (ev.type === "done" || ev.type === "error") {
            ended = true;
            news(chatId);
          }
          switch (ev.type) {
            case "user_message": {
              const real = fromServer(ev);
              if (!real) break;
              if (sent) sent = real.id;
              if (ids.userId) written.delete(ids.userId); // with the data of its files
              if (ids.userId && get().messages[ids.userId]) {
                rekey(chatId, ids.userId, real.id, {
                  createdAt: real.createdAt,
                  skill: real.skill,
                  attachments: real.attachments,
                });
              } else if (!get().messages[real.id]) {
                set((s) => ({ messages: { ...s.messages, [real.id]: real } }));
              }
              // The backend has given a new chat its provisional title by now.
              void refreshChatList();
              break;
            }
            case "message_start": {
              const where = ev.folder == null ? {} : { folder: ev.folder };
              if (replyId && replyId !== ev.message_id && get().messages[replyId]) {
                rekey(chatId, replyId, ev.message_id, {
                  parentId: ev.parent_id,
                  ...(ev.created_at ? { createdAt: ev.created_at } : {}),
                  ...where,
                });
              } else if (get().messages[ev.message_id]) {
                // Re-attached after a reload, or fallen behind: the stream begins it again.
                flush();
                replay = {
                  ...get().messages[ev.message_id]!,
                  content: "",
                  reasoning: "",
                  rounds: [],
                  status: "streaming",
                  promptProgress: undefined,
                  thinkStartedAt: undefined,
                  thinkMs: undefined,
                  compacting: false,
                };
              } else {
                const m = {
                  ...placeholder(ev.parent_id, ev.model),
                  createdAt: ev.created_at ?? nowIso(),
                  ...where,
                };
                set((s) => ({
                  messages: { ...s.messages, [ev.message_id]: { ...m, id: ev.message_id } },
                }));
              }
              replyId = ev.message_id;
              if (!aside) set({ leafId: ev.message_id });
              if (stopOwed && !started) {
                stopOwed = false;
                set({ stopping: true, stopFailed: false });
                void askToStop(ev.message_id);
              }
              started = ev.message_id;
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
                status: "queued",
              };
              patch((m) => {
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
              news(chatId, ev.call_id);
              if (replyId) {
                patchOne(ev.call_id, () => ({
                  status: ev.status,
                  startedAt: ev.started_at,
                  approvalId: ev.approval_id,
                  alwaysId: ev.always_id,
                  ...(ev.arguments !== undefined ? { arguments: ev.arguments } : {}),
                  ...(ev.meta !== undefined ? { meta: ev.meta } : {}),
                }));
                if (ev.status === "needs_approval") showReplay(); // the user has to see it
              }
              break;
            case "tool_progress":
              if (replyId) patchOne(ev.call_id, () => ({ meta: ev.meta }));
              break;
            case "tool_result":
              news(chatId, ev.call_id);
              if (replyId) {
                patchOne(ev.call_id, () => ({
                  status: ev.status ?? (ev.ok ? "done" : "error"),
                  ok: ev.ok,
                  summary: ev.summary,
                  meta: ev.meta,
                  durationMs: ev.duration_ms,
                  cached: ev.cached,
                  ...(ev.arguments !== undefined ? { arguments: ev.arguments } : {}),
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
                  context_parts: ev.context_parts ?? null,
                };
                patch(() => ({ usage }));
              }
              break;
            case "done":
              finish({
                status: ev.finish_reason === "cancelled" ? "stopped" : "done",
                finishReason: ev.finish_reason,
                ...(ev.think_ms != null ? { thinkMs: ev.think_ms } : {}),
                ...(ev.duration_ms != null ? { durationMs: ev.duration_ms } : {}),
              });
              // The title (if any) may still follow; the reply itself is over.
              if (controller === ctrl)
                set({ streaming: false, stopping: false, stopFailed: false });
              break;
            case "prompt_progress":
              if (replyId) {
                patch(() => ({ promptProgress: ev.processed / ev.total }));
              }
              break;
            case "context_trimmed":
              if (replyId) patch(() => ({ contextTrimmed: ev.count }));
              break;
            case "compacting":
              if (replyId) patch(() => ({ compacting: true }));
              break;
            case "compacted":
              if (replyId) {
                patch(() => ({
                  compacting: false,
                  ...(ev.summary
                    ? { compacted: { summary: ev.summary, before: ev.before, after: ev.after } }
                    : {}),
                }));
              }
              break;
            case "stopping":
              if (controller === ctrl) set({ stopping: true, stopFailed: false });
              break;
            case "error":
              finish({
                status: "error",
                error: ev.message,
                ...(ev.duration_ms != null ? { durationMs: ev.duration_ms } : {}),
              });
              if (controller === ctrl)
                set({ streaming: false, stopping: false, stopFailed: false });
              break;
            case "title":
              applyTitle(ev.chat_id, ev.title);
              break;
          }
        }
        // Stream ended without `done` or `error` (server or proxy cut it off).
        flush();
        if (gone ? !heard : !ended && isOpen(chatId)) lost = "The reply was cut off";
      } catch (e) {
        if (cut && isOpen(chatId)) lost = "Stopped";
        if (gone && !heard) lost = "No answer";
        // Not if the chat was left: the reply goes on and is saved.
        if (!ctrl.signal.aborted) {
          const refused = !heard && isRefusal(e);
          conflict = !heard && e instanceof ApiError && e.status === 409;
          const error = e instanceof Error ? e.message : String(e);
          // Unless it was refused, the backend may have taken it all the same.
          if (gone) lost = heard ? null : error;
          else if (req.kind === "attach" || !refused) lost = ended ? null : error;
          else if (replyId) finish({ status: "error", error });
        }
      } finally {
        if (gone) {
          ctrl.abort(); // nobody follows it
          if (lost !== null && sent && back) {
            const id = sent;
            void taken(chatId, id).then((has) => {
              settle(back.n, chatId, has ? undefined : back, has === null ? id : undefined);
              if (has) arrived(chatId);
            });
          }
        }
        if (controller === ctrl) {
          controller = letGo = halt = null;
          follows = nobody; // else it would hold on to what was sent
          if (lost !== null) {
            // It is still "streaming" until it is known what became of it: nothing can be sent
            // on top of a message that may not be there.
            const key = started ?? sent ?? "";
            const now = started ? get().messages[started] : undefined;
            // It counts anew if it got further than ever, however long it took.
            if (sent || (now && (!shown || isBehind(shown, now)))) misses = { id: key, n: 0 };
            const what = {
              chatId,
              id: key,
              named: !!started,
              why: lost,
              back,
              draft,
              stop: stopOwed ? "owed" : stopAsked ? "asked" : undefined,
              conflict,
            } as const;
            void missed(what);
          } else {
            set({ streaming: false, stopping: false, stopFailed: false, aside: false });
            catchUp();
          }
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

    /** A stream broke off: show what became of its reply, and follow it again if it is still
     *  written. */
    async function missed(lost: Lost): Promise<void> {
      const { chatId, id, named, why, back, draft } = lost;
      let stopAsked = lost.stop !== undefined;
      const mine = view;
      const left = () => view !== mine;
      asking = true;
      /** The chat was left, and `has`: whether the backend has the message. */
      const away = (has: boolean | null) => {
        if (!back || named) return;
        settle(back.n, chatId, has ? undefined : back, has === null ? id : undefined);
        if (has) arrived(chatId);
      };
      letGo = back && !named ? () => void underway.set(back.n, { from: view, chatId }) : null;
      let handed = false; // to the stream that follows the reply again
      if (stopAsked) set({ stopping: true, stopFailed: false });
      // The backend knows it by either id.
      halt = () => {
        stopAsked = true;
        set({ stopping: true, stopFailed: false });
        if (id) void stopBehind(chatId, id, () => !handed);
      };
      if (lost.stop === "owed") halt();
      if (misses.id !== id) misses = { id, n: 0 };
      const has = named || !id || (await taken(chatId, id, () => !left() || !!back));
      if (left()) return away(has);
      let full: ChatFull | null = null;
      for (let n = misses.n + 1; has && n <= 3; n++) {
        misses.n = n;
        if (n > 1) await sleep(300 * n);
        if (left()) return away(true);
        full = await Promise.race([read(chatId), sleep(10_000).then(() => null)]).catch(() => null);
        if (left()) return away(true);
        if (!full) continue;
        const reply = full.messages.some(
          (m) => m.role === "assistant" && (m.id === id || m.parent_id === id),
        );
        if (id && !named && !reply) break; // and there won't be one
        asking = false;
        halt = letGo = null;
        due.delete(chatId);
        set({ streaming: false, stopping: false, stopFailed: false, aside: false });
        handed = true;
        show(full);
        // Still written, though it should stop: from here on the user sees if that fails.
        if (stopAsked && id && full.generating && follows(id)) get().stop();
        return;
      }
      asking = false;
      halt = letGo = null;
      set({ streaming: false, stopping: false, stopFailed: false, aside: false });
      if (full) {
        // It has the message, but no reply to it.
        const model = Object.values(get().messages).find((m) => m.status === "streaming")?.model;
        show(full);
        if (get().streaming) return; // another reply is
        addMsgs({ ...placeholder(id, model ?? ""), status: "error", error: why, unsure: true });
      }
      if (has === false && (stopAsked || lost.conflict) && draft && takeBack(id, draft)) {
        open = null;
        if (lost.conflict) due.add(chatId); // there may be a reply that this view doesn't know of
        catchUp();
        return;
      }
      for (const m of Object.values(get().messages)) {
        if (m.status !== "streaming") continue;
        patchMsg(chatId, m.id, () => ({ status: "error", error: why, unsure: has !== false }));
      }
      // If the backend doesn't have it, it is as if it had said no. Else it can be asked again.
      open =
        has === false
          ? null
          : {
              ...lost,
              adrift: !named && !full,
              back: undefined,
              stop: stopAsked ? "asked" : undefined,
            };
      catchUp();
    }

    /** Where the user is once what they sent is off the screen: where they were before (`from`),
     *  or at the end of what follows `parentId`. */
    const endOf = (
      messages: Record<string, Msg>,
      parentId: string | null,
      from?: string | null,
    ) => {
      if (from && messages[from]) return from;
      if (parentId && messages[parentId]) return newestLeaf(messages, parentId);
      const first = Object.values(messages).filter((m) => !m.parentId);
      if (!first.length) return null;
      const newest = first.reduce((a, b) => (b.createdAt >= a.createdAt ? b : a));
      return newestLeaf(messages, newest.id);
    };

    /** Take a message that wasn't sent off the screen, with the reply that says so. */
    const takeAway = (id: string) =>
      set((s) => {
        const messages = Object.fromEntries(
          Object.entries(s.messages).filter(([k, m]) => k !== id && m.parentId !== id),
        );
        const from = s.leafId && messages[s.leafId] ? s.leafId : written.get(id)?.from;
        const leafId = endOf(messages, s.messages[id]!.parentId, from);
        written.delete(id);
        return { messages, leafId };
      });

    /** As if what was sent as `id` never was: back to the message box. False if it isn't shown. */
    const takeBack = (id: string, draft: Sent): boolean => {
      const user = Object.values(get().messages).find((m) => isTemp(m.id) && realId(m.id) === id);
      if (!user) return false;
      set((s) => {
        const messages = Object.fromEntries(
          Object.entries(s.messages).filter(([k, m]) => k !== user.id && m.parentId !== user.id),
        );
        const leafId = endOf(messages, user.parentId, draft.from);
        return { messages, leafId, streaming: false, stopping: false };
      });
      written.delete(user.id); // the draft has it now
      giveBack(draft.n, draft); // before what was written since
      return true;
    };

    /** Whether a message can't be sent yet, as it isn't known what became of the last one, or
     *  which reply it got: then it goes back to the message box, and that is found out. */
    const mustWait = (message: Unsent): boolean => {
      const unknown = asking || (open?.adrift && isOpen(open.chatId));
      if (!unknown && !isBehindHere() && !isUnsettled()) return false;
      if (!isEmpty(message)) giveBack(++sends, message);
      set({ held: true });
      get().reconnect();
      const chatId = get().chat?.id;
      if (chatId) askAgain(chatId);
      catchUp();
      return true;
    };

    /** The nearest message from here up that the backend has. */
    const persisted = (id: string | null): string | null => {
      while (id && isTemp(id)) id = get().messages[id]?.parentId ?? null;
      return id;
    };

    /** Stop a reply whose chat was left, or what was sent as `id` before there is one, for as long
     *  as nothing else sees to it. */
    async function stopBehind(chatId: string, id: string, wanted: () => boolean = () => true) {
      for (let n = 0; n < 8 && wanted(); n++) {
        try {
          await stopChat(chatId, id);
          return;
        } catch (e) {
          if (e instanceof ApiError && e.status < 500) return; // the chat is gone
          await sleep(Math.min(1000 * 2 ** n, 10_000));
        }
      }
      // The user may be back, and see it going on.
      if (wanted() && isOpen(chatId) && follows(id) && get().streaming && !get().stopping) {
        set({ stopFailed: true });
      }
    }

    /** Send a message whose chat was left meanwhile, without touching what is on screen. The
     *  reply is written and saved without anyone following it. Returns whether the backend has
     *  it; null if nobody knows. */
    async function sendBehind(
      req: Extract<StreamRequest, { kind: "send" }>,
    ): Promise<boolean | null> {
      const ctrl = new AbortController();
      let has: boolean | null = null;
      const late = setTimeout(() => ctrl.abort(), 60_000);
      try {
        for await (const ev of streamChat(req, ctrl.signal) as AsyncGenerator<ChatEvent>) {
          if (ev.type !== "error") has = true;
          break;
        }
      } catch (e) {
        if (isRefusal(e)) has = false;
      } finally {
        clearTimeout(late);
        ctrl.abort();
        void refreshChatList();
      }
      has ??= await taken(req.chatId, req.newId);
      // The user may have come back to the chat before its message was there.
      if (has) arrived(req.chatId);
      return has;
    }

    /** Show what came to the open chat behind its back, once nothing else goes on in it. */
    function catchUp() {
      const chatId = get().chat?.id;
      if (!chatId || get().streaming || refreshing === view) return;
      if (due.has(chatId)) void load(chatId, true);
      else offer();
    }

    /** Show a saved chat, unless the user goes elsewhere before it's there. `again`: it is shown
     *  already, and may be used meanwhile, which makes the answer out of date. */
    async function load(chatId: string, again = false) {
      const mine = view;
      const before = turn;
      due.delete(chatId);
      if (again) refreshing = mine;
      try {
        const save = saves.get(chatId);
        if (save) {
          // Else the answer may have the branch before it. Not for long, if it doesn't get there.
          await Promise.race([save.done, new Promise((r) => setTimeout(r, 3000))]);
          if (view !== mine) return;
        }
        const late = () => sleep(15_000).then(() => Promise.reject(new Error("No answer")));
        const full = await (again ? Promise.race([read(chatId), late()]) : read(chatId));
        if (view !== mine) return;
        if (refreshing === mine) refreshing = null;
        if (again && turn !== before) due.add(chatId);
        else show(full);
        catchUp(); // more may have come meanwhile: then it is refreshing again
      } catch (e) {
        if (view !== mine) return;
        if (!again) {
          set({ loading: false, loadError: e instanceof Error ? e.message : String(e) });
          return;
        }
        refreshing = null;
        // Nothing can be sent until it is shown.
        due.add(chatId);
        setTimeout(() => view === mine && catchUp(), 5000);
      }
    }

    /** Put a chat on screen as the backend has it, and follow the reply being written in it. */
    function show(full: ChatFull) {
      const { messages: serverMessages, generating, generating_id, generating_for } = full;
      const chat = settingsIn(full);
      const chatId = chat.id;
      open = null;
      const messages: Record<string, Msg> = {};
      for (const m of serverMessages) {
        const msg = fromServer(m);
        if (msg) messages[msg.id] = msg;
      }
      const old = isOpen(chatId) ? get().messages : {};
      // What is on screen of the reply being written may be more than is saved.
      const now = generating_id ? messages[generating_id] : undefined;
      const seen = generating_id ? old[generating_id] : undefined;
      if (now && seen && isBehind(now, seen)) {
        messages[now.id] = { ...seen, status: "streaming", error: undefined, unsure: undefined };
      }
      // Messages that couldn't be sent stay, with what the user wrote.
      for (const m of Object.values(old)) {
        if (m.role !== "assistant" || m.status !== "error" || !isTemp(m.id)) continue;
        const user = old[m.parentId ?? ""];
        if (!user || !isTemp(user.id) || messages[realId(user.id)]) continue;
        const parentId = messages[user.parentId ?? ""] ? user.parentId : null;
        messages[user.id] = { ...user, parentId };
        messages[m.id] = m;
      }
      chosen ??= saves.get(chatId)?.leafId ?? null; // still not saved
      const kept = chosen && messages[chosen] ? newestLeaf(messages, chosen) : null;
      // One that wasn't sent stays in sight, unless there is something newer.
      const shown = isOpen(chatId) && get().leafId ? messages[get().leafId!] : undefined;
      const above = shown && isTemp(shown.id) ? messages[shown.parentId ?? ""] : undefined;
      const atEnd = above?.parentId === chat.active_leaf_id || written.get(above?.id ?? "")?.edit;
      const unsentLeaf = above && atEnd && !generating ? shown!.id : null;
      const mine = view;
      coming = full.preparing ? mine : null;
      if (coming) {
        setTimeout(() => {
          if (view !== mine || coming !== mine) return;
          coming = null;
          due.add(chatId);
          catchUp();
        }, 500);
      }
      set({
        chat: asChosen(permissions.learn(chat, readAt.get(full) ?? 0)),
        messages,
        leafId: kept ?? unsentLeaf ?? chat.active_leaf_id,
        loading: false,
      });
      if (!get().chat?.temporary) set({ keepState: null });
      for (const id of written.keys()) if (messages[realId(id)]) written.delete(id); // it's there
      publish();
      void saveOwed(chatId);
      if (permissions.isMarked(chatId)) void look(chatId);
      askAgain(chatId);
      offer();
      if (chat.endpoint_id && chat.model_id) {
        useSelection.getState().select({ endpointId: chat.endpoint_id, modelId: chat.model_id });
      }
      if (generating) {
        const [messageId, sentAs] = [generating_id ?? null, generating_for ?? null];
        void run({ kind: "attach", chatId, messageId, sentAs }, {});
      }
    }

    /** Create the chat on the backend if this is its first message. */
    async function ensureChat(
      selection: Selection,
      newId: string,
      stop: AbortSignal,
    ): Promise<ChatMeta> {
      const mine = view;
      const existing = get().chat;
      if (existing) return existing;
      /** Wait for it, unless the message is stopped. */
      const waitFor = async (made: Making) => {
        made.wanted = true;
        try {
          return await within(15_000, () => made.chat, stop);
        } finally {
          made.wanted = false;
        }
      };
      const before = alike();
      if (before) return waitFor(before);
      const settings = newSettings();
      const { draft } = get();
      const input = {
        new_id: newId,
        ...settings,
        endpoint_id: selection.endpointId,
        model_id: selection.modelId,
      };
      const make = async () => {
        const chat = await within(15_000, (signal) => createChat(input, signal));
        if (closed) {
          discard(chat);
          throw new Error("Closed");
        }
        // Without a message that waits for it, it is only for a user who still wants such a chat:
        // they may have switched to a temporary one since, or back.
        const same = made.settings === JSON.stringify(newSettings());
        const fits = made.wanted || (same && !get().streaming);
        if (view !== mine || get().chat || !fits) {
          const left = leftWith.get(chat.id);
          if (left && !chat.temporary) catchUpPermissions(chat, left.allow, left.since);
          discard(chat); // if it is temporary: it was left, which is its end
          if (!chat.temporary) void refreshChatList();
          return chat;
        }
        owe(chat.id, made.changed());
        const wanted = get().draft.allow_tools;
        set({ chat: asChosen(chat), draft: emptyDraft(), prefill: null });
        if (wanted) catchUpPermissions(chat, wanted);
        // What was given back here, if the message box hasn't taken it yet.
        for (const r of returned) if (r.now && !r.chatId) r.chatId = chat.id;
        offer();
        if (!chat.temporary) {
          useUi.getState().navigate({ view: "chat", chatId: chat.id });
          void refreshChatList();
        }
        void saveOwed(chat.id);
        return chat;
      };
      const made: Making = {
        ...{ id: newId, from: mine, settings: JSON.stringify(settings), wanted: true },
        changed: () =>
          Object.fromEntries(
            Object.entries(get().draft).filter(
              ([k, v]) =>
                k !== "allow_tools" &&
                (k !== "work_dir" || (!settings.temporary && !passage)) &&
                JSON.stringify(v ?? null) !== JSON.stringify(draft[k as keyof Draft] ?? null),
            ),
          ),
        chat: Promise.resolve().then(make),
      };
      making = made;
      const over = () => {
        if (making === made) making = null;
        leftWith.delete(made.id);
      };
      made.chat.then(over, over);
      return waitFor(made);
    }

    /** Send a message, once its chat is made and its files are uploaded. */
    async function deliver(user: Msg, selection: Selection, draft: Sent): Promise<void> {
      const reply = placeholder(user.id, selection.modelId);
      draft.from = get().leafId;
      addMsgs(user, reply);
      turn += 1;
      set({ streaming: true, stopping: false, stopFailed: false });
      const ctrl = new AbortController();
      sending = ctrl;
      const mine = view;
      const left = () => view !== mine;
      const { n } = draft;
      written.set(user.id, draft);
      // A new chat may be opened from the list before the answer to making it is there.
      const newId = alike()?.id ?? realId(tempId());
      const track = { from: mine, chatId: get().chat?.id ?? newId };
      underway.set(n, track);
      /** As if it was never sent: back to the message box. */
      const unsend = () => takeBack(realId(user.id), draft);
      const wasTemporary = !get().chat && get().temporary;
      let chat: ChatMeta | null = get().chat;
      const isNew = !chat;
      const attachmentIds: string[] = [];
      try {
        chat = await ensureChat(selection, track.chatId, ctrl.signal);
        track.chatId = chat.id;
        ctrl.signal.throwIfAborted();
        if (left() && chat.temporary) {
          underway.delete(n);
          return;
        }
        await settled(chat.id, ctrl.signal);
        // Upload, then point the optimistic message's files at the stored ones.
        for (const { id } of user.attachments) {
          const f = draft.files.find((f) => f.key === id);
          if (!f) {
            attachmentIds.push(id); // it is there already
            continue;
          }
          const [chatId, file] = [chat.id, { name: f.name, mime: f.mime, data: f.data }];
          const upload = (signal: AbortSignal) => uploadAttachment(chatId, file, signal);
          const meta = await within(120_000, upload, ctrl.signal);
          ctrl.signal.throwIfAborted();
          attachmentIds.push(meta.id);
          patchMsg(chat.id, user.id, (m) => ({
            attachments: m.attachments.map((a) =>
              a.id === f.key ? { ...a, ...meta, preview: undefined } : a,
            ),
          }));
        }
        await settled(chat.id, ctrl.signal); // they may have been changed since
      } catch (e) {
        if (left()) {
          // Its text is there again when the user comes back.
          const back = !passage && !chat?.temporary && !wasTemporary;
          settle(n, chat?.id ?? "", back ? draft : undefined);
          return;
        }
        underway.delete(n);
        sending = null;
        if (ctrl.signal.aborted || e instanceof NotSaved) {
          unsend(); // stopped before the backend had the message
          return;
        }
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
      const req = {
        kind: "send" as const,
        chatId: chat.id,
        content: user.content,
        attachments: attachmentIds,
        // A chat made for it can have been found, and written in, before it gets there.
        parentId: isNew ? undefined : user.parentId,
        endpointId: selection.endpointId,
        model: selection.modelId,
        newId: realId(user.id),
      };
      if (left()) {
        const has = await sendBehind(req);
        const failed = has ? undefined : draft;
        settle(n, req.chatId, failed, has === null ? req.newId : undefined);
        return;
      }
      underway.delete(n);
      sending = null; // from here on, the backend stops it
      const ids = { userId: user.id, replyId: reply.id };
      await run(req, ids, draft);
    }

    function leave() {
      letGo?.();
      // What nobody could tell the fate of yet: that is found out when the user is back.
      if (open?.adrift && !passage && !get().chat?.temporary) {
        const message = open.draft ?? { n: ++sends, text: "", files: [] };
        queue({ n: message.n, chatId: open.chatId, message, unsure: open.id });
      }
      saveUnsent();
      // Known by now: the chat may be opened from the list before the answer is there.
      if (making?.from === view && making.wanted) {
        owe(making.id, making.changed());
        const allow = get().draft.allow_tools;
        if (allow) leftWith.set(making.id, { allow, since: [] });
      }
      get().typed.reading.forEach((r) => r.stop());
      for (const r of returned) r.now = false;
      controller = letGo = halt = null;
      chosen = null;
      misses = { id: "", n: 0 };
      open = null;
      asking = false;
      due.clear();
      sending = null; // it's still sent: only Stop prevents that
      view = {};
      discard(get().chat);
      closed = !!passage;
      set({ place: ++places });
    }

    return {
      ...blank(),
      place: 0,
      answers: {},
      temporary: false,

      async open(chatId) {
        if (get().chat?.id === chatId) return;
        leave();
        set({ ...blank(), loading: true, temporary: false, chat: null });
        await load(chatId);
      },

      newChat(opts) {
        leave();
        set({
          ...blank(),
          temporary: opts?.temporary ?? false,
          prefill: opts?.prefill ?? null,
          typed: nothing(opts?.prefill),
          draft: opts?.draft ?? emptyDraft(),
        });
        if (!opts?.prefill && !opts?.temporary) offer();
      },

      setTemporary(on) {
        // A temporary chat keeps nothing on disk, so it can't work in a folder.
        if (!get().chat && !get().streaming && !get().loading)
          set((s) => ({
            temporary: on,
            ...(on ? { draft: { ...s.draft, work_dir: null }, folderErr: null } : {}),
          }));
      },

      async send(text, selection, files = []) {
        const content = text.trim();
        if ((!content && files.length === 0) || mustWait({ text, files }) || get().streaming)
          return;
        const user: Msg = {
          id: tempId(),
          parentId: persisted(get().leafId),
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
            ...(f.preview ? { preview: f.preview } : {}),
          })),
        };
        await deliver(user, selection, { n: ++sends, text, files });
      },

      type(place, change) {
        if (get().place === place) set((s) => ({ typed: change(s.typed) }));
      },

      takeUnsent() {
        if (!get().unsent) return null;
        const back = ready();
        returned = returned.filter((r) => !back.includes(r));
        set({ unsent: null });
        return back.length ? asOne(back) : null;
      },

      async edit(messageId, text, selection) {
        const content = text.trim();
        const original = get().messages[messageId];
        if (!original || (!content && original.attachments.length === 0)) return;
        // Instead of one that wasn't sent: then that one's files may not be uploaded yet.
        const before = written.get(messageId);
        const { parentId, attachments } = original;
        const edit = before ? before.edit : { parentId, attachments };
        const message: Unsent = { text, files: before?.files ?? [], ...(edit ? { edit } : {}) };
        const held = mustWait(message);
        if (!held && get().streaming) return;
        if (before) takeAway(messageId);
        if (held) return offer();
        const user: Msg = {
          ...original, // with its files
          id: tempId(),
          parentId: persisted(parentId),
          content,
          createdAt: nowIso(),
          skill: undefined, // the backend finds it again in the new text
          bookmarked: undefined, // a new message, without it
        };
        await deliver(user, selection, { ...message, n: ++sends });
      },

      async regenerate(messageId, selection, once = false) {
        const { chat, messages, streaming } = get();
        const target = messages[messageId];
        if (!chat || streaming || !target) return;
        const parentId = target.role === "assistant" ? target.parentId : target.id;
        if (!parentId || isTemp(parentId)) return;
        if (mustWait({ text: "", files: [] })) return;
        const reply = placeholder(parentId, selection.modelId);
        const before = get().leafId;
        addMsgs(reply);
        if (owed.has(chat.id) || permitting.has(chat.id)) {
          const ctrl = new AbortController();
          sending = ctrl;
          set({ streaming: true, stopping: false, stopFailed: false });
          const mine = view;
          const error = await settled(chat.id, ctrl.signal).then(
            () => null,
            (e: unknown) => e,
          );
          if (view !== mine) return;
          sending = null;
          if (error) {
            set((s) => {
              const messages = { ...s.messages };
              delete messages[reply.id];
              return { messages, leafId: before, streaming: false, stopping: false };
            });
            return;
          }
        }
        await run(
          {
            kind: "regenerate",
            chatId: chat.id,
            // One that never was a message of the backend's: a reply to the same message.
            messageId: isTemp(messageId) ? parentId : messageId,
            endpointId: selection.endpointId,
            model: selection.modelId,
            once,
            newId: realId(reply.id),
          },
          { replyId: reply.id },
        );
      },

      switchBranch(messageId, dir) {
        const { chat, messages, streaming, aside } = get();
        if (!chat || (streaming && !aside)) return;
        const { list, index } = siblingsOf(messages, messageId);
        const target = list[index + dir];
        if (!target) return;
        const leafId = newestLeaf(messages, target.id);
        set({ leafId });
        if (!isTemp(leafId)) {
          chosen = leafId;
          // If this comes late, after a newer message, the backend leaves it out.
          const newest = Object.values(messages)
            .filter((m) => !isTemp(m.id))
            .reduce((a, b) => (b.createdAt >= a.createdAt ? b : a));
          const patch = { active_leaf_id: leafId, newest_id: newest.id };
          const save = () => updateChat(chat.id, patch).catch(() => {});
          const before = saves.get(chat.id)?.done;
          const mine = { leafId, done: before ? before.then(save) : save() };
          saves.set(chat.id, mine);
          void mine.done.then(() => {
            if (saves.get(chat.id) === mine) saves.delete(chat.id);
          });
        }
      },

      stop() {
        if (!get().streaming) return;
        if (sending) {
          set({ stopping: true });
          sending.abort();
          return;
        }
        // The backend lets a file change under way finish, saves what was written so far and ends
        // the stream with `done: cancelled`.
        halt?.();
      },

      reconnect() {
        if (!open || asking || get().streaming || !isOpen(open.chatId)) return;
        misses = { id: "", n: 0 };
        set({ streaming: true, stopping: !!open.stop, stopFailed: false });
        void missed(open);
      },

      answerTool(callId, approve, always = false, settled = false) {
        return answerCall(callId, approve, { always, ...(settled ? { settled } : {}) });
      },

      answerQuestion(callId, answer) {
        return answerCall(callId, answer !== null, answer === null ? {} : { answer });
      },

      async undo(messageId, token, keep) {
        const chat = get().chat;
        if (!chat) return;
        const { undone } = await undoReply(chat.id, messageId, token, keep);
        for (const id of undone) patchMsg(chat.id, id, () => ({ undone: true }));
      },

      async bookmark(messageId, on) {
        const chat = get().chat;
        if (!chat) return;
        const show = (bookmarked: boolean) => patchMsg(chat.id, messageId, () => ({ bookmarked }));
        const mark = marking.get(messageId) ?? {
          n: 0,
          saved: !!get().messages[messageId]?.bookmarked,
          done: Promise.resolve(),
        };
        marking.set(messageId, mark);
        const n = ++mark.n;
        show(on);
        // One at a time, so that they arrive in order. Only the latest click counts.
        const mine = mark.done.then(async () => {
          if (mark.n !== n) return;
          try {
            await within(15_000, (signal) => bookmarkMessage(chat.id, messageId, on, signal));
            mark.saved = on;
          } catch (e) {
            if (mark.n === n) throw e;
          }
        });
        mark.done = mine.catch(() => {});
        try {
          await mine;
        } finally {
          if (mark.n === n) {
            marking.delete(messageId);
            show(mark.saved); // also if the chat was loaded again meanwhile
          }
        }
      },

      async update(patch) {
        const chat = get().chat;
        if (!chat) {
          const { permit_tools: more = [], ask_tools: less = [] } = patch;
          const main = passage && useChat.getState().chat;
          const inherited = main && main.id === passage.chatId ? main.allow_tools : defaults();
          const allow = (had: string[] = inherited) =>
            patch.allow_tools === null
              ? []
              : [...had.filter((t) => !more.map(toolOf).includes(toolOf(t))), ...more].filter(
                  (t) => !less.map(toolOf).includes(toolOf(t)),
                );
          const permits = patch.allow_tools === null || more.length + less.length > 0;
          set((s) => ({
            draft: {
              allow_tools: permits ? allow(s.draft.allow_tools) : s.draft.allow_tools,
              system_prompt:
                patch.system_prompt !== undefined ? patch.system_prompt : s.draft.system_prompt,
              params: patch.params !== undefined ? (patch.params ?? {}) : s.draft.params,
              tools: patch.tools !== undefined ? patch.tools : s.draft.tools,
              skills: patch.skills !== undefined ? patch.skills : s.draft.skills,
              work_dir: patch.work_dir !== undefined ? patch.work_dir : s.draft.work_dir,
            },
            ...(patch.work_dir !== undefined ? { folderErr: null } : {}),
          }));
          return;
        }
        if (Object.keys(patch).every(isSetting)) {
          owe(chat.id, patch as Partial<Settings>);
          set({ chat: asChosen(chat) });
          return saveOwed(chat.id);
        }
        if (patch.allow_tools === null) leftWith.delete(chat.id);
        const changes = [...(patch.permit_tools ?? []), ...(patch.ask_tools ?? [])];
        leftWith.get(chat.id)?.since.push(...changes.map(toolOf));
        if (patch.permit_tools) return permitted(chat.id, permit(chat.id, patch.permit_tools));
        if (patch.ask_tools || patch.allow_tools === null)
          return permitted(chat.id, askFor(chat.id, patch.ask_tools ?? null));
        const asked = permissions.now();
        try {
          const updated = await within(15_000, (signal) => updateChat(chat.id, patch, signal));
          learn(updated, asked);
          if (patch.title !== undefined) applyTitle(chat.id, updated.title);
        } catch (e) {
          void look(chat.id); // it may be saved all the same
          throw e;
        }
      },

      setFolder(path) {
        // It counts from now on. The backend checks it when it is saved, or the chat is made.
        const wanted = path?.trim() || null;
        const isNew = !get().chat;
        if (isNew && get().temporary) return;
        void get().update({ work_dir: wanted });
        if (!isNew || !wanted) return;
        // For a new chat that is later, so ask now what it will say: only to show it.
        const { place } = get();
        const isStill = () => {
          const s = get();
          return s.place === place && !s.chat && s.draft.work_dir === wanted;
        };
        within(15_000, (signal) => checkFolder(wanted, signal)).then(
          ({ path: whole }) => {
            if (isStill() && !making) {
              set((s) => ({ draft: { ...s.draft, work_dir: whole }, folderErr: null }));
            }
          },
          (e: unknown) => {
            if (isStill() && e instanceof ApiError) set({ folderErr: e.message });
          },
        );
      },

      dropPermissionErr() {
        set({ permissionErr: null });
      },

      retrySettings(discard = false) {
        const chat = get().chat;
        if (!chat) return;
        void saveOwed(chat.id, discard);
      },

      async settingsSaved(chatId) {
        try {
          await settled(chatId, new AbortController().signal);
        } catch (e) {
          const why = e instanceof NotSaved ? e.message : "No answer";
          throw new Error(`The chat's settings couldn't be saved: ${why}`, { cause: e });
        }
      },

      async keep() {
        const chat = get().chat;
        if (!chat?.temporary || keeping.has(chat.id)) return;
        keeping.add(chat.id);
        set({ keepState: "asked" });
        try {
          const done = () => {
            set({ temporary: false });
            useUi.getState().navigate({ view: "chat", chatId: chat.id }, { replace: true });
          };
          for (let n = 1, behind = 0; ; n++) {
            try {
              const asked = permissions.now();
              const kept = await within(15_000, () => keepChat(chat.id, ++attempts));
              if (!isOpen(chat.id)) return;
              learn(kept, asked);
              return done();
            } catch (e) {
              if (isOpen(chat.id)) {
                if (!get().chat?.temporary) return done(); // another answer said that it is saved
                if (isNotSaved(e)) throw e;
                // It may be. Until that is known it is asked for again, which does no harm.
                set({ keepState: "unsure" });
              } else if (++behind === 4 || (e instanceof ApiError && e.status < 500)) {
                return; // nobody would see the error
              }
              await sleep(Math.min(1000 * n, 5000));
            }
          }
        } finally {
          keeping.delete(chat.id);
          if (isOpen(chat.id)) {
            set({ keepState: null });
            offer();
          }
          void refreshChatList(); // also on an error: it may be saved all the same
        }
      },

      dropIfOpen(chatIds) {
        const chat = get().chat;
        if (chat && chatIds.includes(chat.id)) {
          controller?.abort();
          controller = letGo = halt = open = null;
          asking = false;
          chosen = null;
          sending = null;
          view = {};
          set({ ...blank(), temporary: false, place: ++places });
        }
      },
    };
  };

/** The open chat. */
export const useChat = create<ChatState>()(chatState());

export type ChatStore = StoreApi<ChatState>;

/** Another store like that, for a test that must not inherit anything. */
export const createChatStore = (): ChatStore => createStore<ChatState>()(chatState());

/** A side chat. It's over after `newChat()`, which deletes it. */
export const createSideChat = (passage: Passage, draft: Draft): ChatStore => {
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
    discard(useChat.getState().chat, true);
  });
}
