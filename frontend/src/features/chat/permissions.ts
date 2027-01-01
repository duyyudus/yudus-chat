/**
 * What is known for certain of chats' settings, and of the answers the user gave to tool calls
 * that ask.
 *
 * Requests, their answers and the events of a reply come in any order, late, twice or never. So
 * nothing here follows from when something came, or from an event. Only what the backend says of a
 * chat at one moment counts (a `ChatMeta` with `as_of` and `asking`):
 *
 * - Of two, the one with the higher `as_of` is right, whichever came last.
 * - An "Always allow" may count until the backend, asked after it was sent, no longer has that
 *   offer open. Until then its tool is listed as one that may run without asking.
 * - The same goes for a tool allowed in the composer, until the backend has taken that change or a
 *   later one (they are numbered): then it can't come any more.
 * - An answer that got lost can be given again once the backend, asked after that, still has the
 *   question open. It is never sent again by itself.
 */

import type { ChatMeta, ToolInfo } from "@/lib/api";

/** Before a tool's name in `allow_tools`: the model decides which of its calls ask. */
const AUTO = "auto:";
export const autoFor = (tool: string) => AUTO + tool;
export const isAuto = (permission: string) => permission.startsWith(AUTO);
/** The tool an entry of `allow_tools` is about. */
export const toolOf = (permission: string) =>
  isAuto(permission) ? permission.slice(AUTO.length) : permission;

/** `allow_tools` of a new chat, as the backend makes it. */
export const defaultsOf = (tools: ToolInfo[]) =>
  tools.filter((t) => t.auto).map((t) => autoFor(t.name));

/** What became of the user's answer to a question. `open`: it didn't count, for the reason in
 *  `error`, so the question can be answered again. */
export interface Answer {
  state: "sending" | "checking" | "taken" | "open";
  error?: string;
}

export interface SentAnswer extends Answer {
  chatId: string;
  callId: string;
  /** The `approval_id` it is to. */
  question: string;
  /** The `always_id` it may still make its tool run without asking by. */
  always: string | null;
  tool: string;
  sentAt: number;
  lostAt?: number;
}

/** A change that allows tools, until it is known what became of it. */
export interface Grant {
  chatId: string;
  tools: string[];
  n: number;
  /** Those of them the user hasn't chosen something else for since. */
  wanted: string[];
  /** It can't come any more. Its request may still be told so, and want to try again. */
  over: boolean;
}

const isOlder = (a: ChatMeta, b: ChatMeta) =>
  !!b.as_of && (!a.as_of || (a.as_of.run === b.as_of.run && a.as_of.n < b.as_of.n));

export class Permissions {
  /** Orders what this side does: what is asked after something else has a higher number. */
  private clock = 0;
  private known = new Map<string, ChatMeta>();
  private sent: SentAnswer[] = [];
  private grants: Grant[] = [];
  /** Chats to be asked about, since when. */
  private marked = new Map<string, number>();

  /** To be called right before the backend is asked for what is given to `learn`. */
  now(): number {
    return ++this.clock;
  }

  /** The chat has to be looked at: something may have changed. */
  mark(chatId: string): void {
    this.marked.set(chatId, this.now());
  }

  isMarked(chatId: string): boolean {
    return this.marked.has(chatId);
  }

  /** Take what the backend said when it was asked at `asked`. Returns the newest there is. */
  learn(said: ChatMeta, asked: number): ChatMeta {
    const { asking = [], ...chat } = said;
    if ((this.marked.get(chat.id) ?? Infinity) < asked) this.marked.delete(chat.id);
    for (const a of this.sent) {
      if (a.chatId !== chat.id || a.sentAt > asked) continue;
      const open = asking.find((q) => q.id === a.question);
      if (open?.always_id !== a.always) a.always = null;
      if (!open) a.state = "taken";
      else if (a.state === "checking" && a.lostAt! < asked) a.state = "open";
    }
    const known = this.known.get(chat.id);
    if (known && isOlder(chat, known)) return known;
    this.known.set(chat.id, chat);
    return chat;
  }

  /** The user answers a question; null if an answer to it is on its way or was taken. */
  send(answer: Pick<SentAnswer, "chatId" | "callId" | "question" | "always" | "tool">) {
    const last = this.sent.findLast((a) => a.question === answer.question);
    if (last && last.state !== "open") return null;
    const a: SentAnswer = { ...answer, state: "sending", sentAt: this.now() };
    this.sent.push(a);
    return a;
  }

  accepted(a: SentAnswer): void {
    a.always = null; // the settings in the backend's answer say it
    a.state = "taken";
  }

  refused(a: SentAnswer, error: string): void {
    a.always = null;
    if (a.state === "taken") return;
    a.state = "open";
    a.error = error;
  }

  /** Nobody knows whether it got there, or will. */
  lost(a: SentAnswer, error: string): void {
    this.mark(a.chatId);
    if (a.state === "taken") return;
    a.state = "checking";
    a.error = error;
    a.lostAt = this.clock;
  }

  /** Whether news of the call (or any of the chat) may tell what became of an answer. */
  isWaiting(chatId: string, callId?: string): boolean {
    return this.sent.some(
      (a) =>
        a.chatId === chatId &&
        (!callId || a.callId === callId) &&
        (a.always !== null || a.state === "checking"),
    );
  }

  /** Tools are being allowed, by change `n` of the chat's permissions. */
  grant(chatId: string, tools: string[], n: number): Grant {
    const g = { chatId, tools, n, wanted: tools, over: false };
    this.grants.push(g);
    return g;
  }

  /** The user wants something else for these tools (null: all): allowing them isn't to be tried
   *  again. */
  withdraw(chatId: string, tools: string[] | null): void {
    const names = tools?.map(toolOf);
    for (const g of this.grants) {
      if (g.chatId === chatId)
        g.wanted = names ? g.wanted.filter((t) => !names.includes(toolOf(t))) : [];
    }
  }

  /** The backend took change `n`, so it takes none before it any more. To be followed by `learn`
   *  with what it said then. */
  reached(chatId: string, n: number): void {
    for (const g of this.grants) if (g.chatId === chatId && g.n <= n) g.over = true;
  }

  /** Its request is done with: it isn't tried again. */
  drop(grant: Grant): void {
    this.grants = this.grants.filter((g) => g !== grant);
  }

  isOpen(grant: Grant): boolean {
    return this.grants.includes(grant) && !grant.over;
  }

  /** Tools that may run without asking, or soon will. */
  maybe(chatId: string): string[] {
    const mine = this.sent.filter((a) => a.chatId === chatId && a.always !== null);
    const open = this.grants.filter((g) => g.chatId === chatId && !g.over);
    const granted = open.flatMap((g) => g.tools);
    return [...new Set([...mine.map((a) => a.tool), ...granted])];
  }

  /** For tests, which use the same ids again. */
  reset(): void {
    this.known.clear();
    this.marked.clear();
    this.sent = [];
    this.grants = [];
  }

  /** By question. */
  answers(): Record<string, Answer> {
    return Object.fromEntries(
      this.sent.map(({ question, state, error }) => [question, { state, error }]),
    );
  }
}

export const permissions = new Permissions();
