/**
 * The rules for sending messages and keeping chats, with the real store and a backend in a few
 * lines, whatever order things happen in (see permissions.test.ts):
 *
 * 1. What the user sent is in a chat once, or it is back in the message box or on screen as not
 *    sent, once. Only what was in a temporary chat that was left may be gone.
 * 2. A message follows the one before it: a chat in which nobody edits has no branches.
 * 3. A chat that is saved is never shown as one that will be deleted, and nothing is sent in a
 *    chat while it isn't known whether it was saved.
 * 4. The user is never stuck.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ServerMessage } from "@/lib/api";
import { calm, orders, playAll, random } from "./orders.testing";
import { permissions } from "./permissions";
import { useChat } from "./store";

const state = () => useChat.getState();
const sel = { endpointId: "ep1", modelId: "m1" };

type Ev = [string, Record<string, unknown>];
type Result = { status: number; body?: unknown; reply?: Reply };

interface Reply {
  id: string;
  /** What was sent for it. */
  to: string;
  text: string;
  events: Ev[];
  over: boolean;
}

interface Chat {
  id: string;
  temporary: boolean;
  messages: ServerMessage[];
  withdrawn: Set<string>;
  /** The reply being written. */
  reply: Reply | null;
  /** A message that was let in, but isn't there yet. */
  preparing: { id: string; go: () => void } | null;
  /** The latest try to keep it. */
  attempt: number;
}

const no = (status: number, detail: string): Result => ({ status, body: { detail } });

/** Does what the backend does with chats and messages. */
class Backend {
  chats = new Map<string, Chat>();
  private n = 0;
  private ids = 0;

  constructor(private next: () => number) {
    this.add("a", false);
    this.add("b", false);
  }
  private names = new Map<string, string>();
  /** Short names, for reading. */
  name(id: string) {
    if (id.length < 5) return id;
    if (!this.names.has(id)) this.names.set(id, `c${this.names.size + 1}`);
    return this.names.get(id)!;
  }
  add(id: string, temporary: boolean) {
    const chat = { id, temporary, messages: [], withdrawn: new Set<string>() };
    this.chats.set(id, { ...chat, reply: null, preparing: null, attempt: 0 });
  }
  private json(c: Chat) {
    return {
      ...{ id: c.id, title: "T", endpoint_id: "ep1", model_id: "m1", system_prompt: null },
      ...{ params: {}, tools: null, skills: null, allow_tools: [], pinned: false, work_dir: null },
      ...{ active_leaf_id: c.messages.at(-1)?.id ?? null, temporary: c.temporary },
      ...{ created_at: "", updated_at: "", as_of: { run: "r", n: ++this.n }, asking: [] },
    };
  }
  private message(id: string, parent_id: string | null, role: string, content: string) {
    const at = new Date(Date.UTC(2026, 11, 23) + ++this.ids * 1000).toISOString();
    return {
      ...{ id, parent_id, role, content, reasoning: null, created_at: at },
      model_id: role === "assistant" ? "m1" : null,
      stats: role === "assistant" ? { status: "streaming" } : null,
    } as unknown as ServerMessage;
  }
  /** `done`: gives the answer, maybe later. */
  ask(what: string, id: string, body: Record<string, unknown>, done: (r: Result) => void) {
    if (what === "create") {
      const made = String(body.new_id);
      this.add(made, !!body.temporary);
      return done({ status: 201, body: this.json(this.chats.get(made)!) });
    }
    const c = this.chats.get(id);
    if (!c) return done(no(404, "Chat not found"));
    const named = String(body.message_id ?? body.new_id ?? "");
    const has = c.messages.some((m) => m.id === named) || c.reply?.to === named;
    switch (what) {
      case "load":
        return done({
          status: 200,
          body: {
            ...this.json(c),
            messages: c.messages.map((m) => ({ ...m })),
            generating: !!c.reply,
            generating_id: c.reply?.id ?? null,
            generating_for: c.reply?.to ?? null,
            preparing: !!c.preparing && !c.reply,
          },
        });
      case "messages": {
        if (c.reply || c.preparing) return done(no(409, "Busy, or sent already"));
        const refuse = () => {
          if (c.messages.some((m) => m.id === named)) return no(409, "This was sent already");
          return c.withdrawn.has(named) ? no(409, "This was stopped before it began") : null;
        };
        const refused = refuse();
        if (refused) return done(refused);
        const last = c.messages.at(-1)?.id ?? null;
        const parent = body.parent_id === undefined ? last : (body.parent_id as string | null);
        if (parent && !c.messages.some((m) => m.id === parent)) return done(no(422, "No such"));
        const go = () => {
          c.preparing = null;
          const late = refuse();
          if (late) return done(late);
          const user = this.message(named, parent, "user", String(body.content));
          c.messages.push(user);
          const r = `r${++this.ids}`;
          const answer = this.message(r, named, "assistant", "");
          c.messages.push(answer);
          const start = { message_id: r, parent_id: named, model: "m1" };
          const events: Ev[] = [
            ["user_message", { ...user }],
            ["message_start", { ...start, created_at: answer.created_at }],
          ];
          c.reply = { id: r, to: named, text: "", events, over: false };
          done({ status: 200, reply: c.reply });
        };
        c.preparing = { id: named, go };
        if (this.next() < 0.5) go();
        return;
      }
      case "withdraw":
        if (c.preparing?.id === named) return done({ status: 200, body: { state: "preparing" } });
        if (!has) c.withdrawn.add(named);
        return done({ status: 200, body: { state: has ? "here" : "withdrawn" } });
      case "stop": {
        const stopped = !!c.reply && (c.reply.id === named || c.reply.to === named);
        if (stopped) this.end(c, "cancelled");
        else if (!has) c.withdrawn.add(named);
        return done({ status: 200, body: { stopped, stopping: false } });
      }
      case "stream":
        return done(c.reply ? { status: 200, reply: c.reply } : { status: 204 });
      case "keep": {
        if (!c.temporary) return done({ status: 200, body: this.json(c) });
        if (Number(body.attempt) < c.attempt) return done(no(409, "Asked for again since"));
        c.attempt = Number(body.attempt);
        if (c.reply || c.preparing) return done(no(409, "Busy"));
        const luck = this.next();
        if (luck < 0.2) return done(no(507, "The chat couldn't be saved"));
        c.temporary = false;
        return done(luck < 0.4 ? no(500, "Oops") : { status: 200, body: this.json(c) });
      }
      case "discard":
        if (c.temporary) this.chats.delete(id);
        return done({ status: 204 });
    }
    throw new Error(`What is ${what}?`);
  }
  write(c: Chat) {
    c.reply!.text += "x";
    c.reply!.events.push(["content_delta", { text: "x" }]);
    c.messages.at(-1)!.content = c.reply!.text;
  }
  end(c: Chat, why = "stop") {
    c.reply!.over = true;
    c.reply!.events.push(["done", { finish_reason: why }]);
    c.messages.at(-1)!.stats = { status: why === "stop" ? "done" : "stopped" } as never;
    c.reply = null;
  }
}

/** A request on its way: see permissions.test.ts. */
interface Request {
  what: string;
  got: boolean;
  result?: Result;
  heard: boolean;
  take: () => void;
  reply: () => void;
  lose: (e?: unknown) => void;
}

interface Line {
  reply: Reply;
  sent: number;
  to: ReadableStreamDefaultController;
  open: boolean;
}

const words = (text: string) => text.match(/m\d+/g) ?? [];

async function play(seed: number) {
  permissions.reset();
  useChat.setState({ chat: null });
  const next = random(seed);
  const pick = <T>(list: T[]): T => list[Math.floor(next() * list.length)]!;
  const log: string[] = [];
  const wrong: string[] = [];
  const backend = new Backend(next);
  let net: Request[] = [];
  const lines: Line[] = [];
  let healed = false;

  const pump = (l: Line, upTo = Infinity) => {
    while (l.open && l.sent < Math.min(l.reply.events.length, upTo)) {
      const [e, d] = l.reply.events[l.sent++]!;
      l.to.enqueue(new TextEncoder().encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`));
      if (e === "done") {
        l.open = false;
        l.to.close();
      }
    }
  };
  const cut = (l: Line, e: unknown) => {
    if (!l.open) return;
    l.open = false;
    l.to.error(e);
  };
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    const [, id = "", rest = ""] = /^\/api\/chats(?:\/([^/?]+))?(?:\/([a-z]+))?/.exec(url) ?? [];
    if (!url.startsWith("/api/chats") || (!id && method === "GET")) {
      return Promise.resolve(Response.json([]));
    }
    const what = !id ? "create" : method === "DELETE" ? "discard" : rest || "load";
    const body = typeof init.body === "string" ? JSON.parse(init.body) : {};
    const { chat, keepState } = state();
    if (what === "messages" && chat?.id === id && chat.temporary && keepState) {
      wrong.push("a message was sent in a chat that may have been saved");
    }
    return new Promise<Response>((yes, fail) => {
      let line: Line | null = null;
      const r: Request = {
        ...{ what, got: false, heard: false },
        take() {
          if (r.got) return;
          r.got = true;
          backend.ask(what, id, body, (result) => {
            r.result = result;
            if (healed) r.reply();
          });
        },
        reply() {
          if (r.heard) return;
          r.heard = true;
          const { status, body, reply } = r.result!;
          if (status === 204) return yes(new Response(null, { status }));
          if (!reply) return yes(Response.json(body, { status }));
          const stream = new ReadableStream({
            start(to) {
              line = { reply, sent: 0, to, open: true };
              lines.push(line);
            },
            cancel: () => void (line!.open = false),
          });
          yes(new Response(stream));
        },
        lose(e = new TypeError("Failed to fetch")) {
          if (line) cut(line, e);
          if (r.heard) return;
          r.heard = true;
          fail(e);
        },
      };
      const stop = () => r.lose(new DOMException("Aborted", "AbortError"));
      if (init.signal?.aborted) return stop();
      init.signal?.addEventListener("abort", stop);
      if (healed) r.take();
      else net.push(r);
    });
  });

  // --- the user -------------------------------------------------------------------------

  /** What is in the message box. */
  let box: string[] = [];
  let typed = 0;
  /** What was sent since the chat on screen was opened. */
  let here: string[] = [];
  /** What may be gone. */
  const gone = new Set<string>();
  const chatHere = () => backend.chats.get(state().chat?.id ?? "");
  /** Shown as not sent, for certain or not. */
  const failed = () =>
    Object.values(state().messages)
      .filter((m) => m.role === "user" && m.id.startsWith("tmp-"))
      .filter((m) =>
        Object.values(state().messages).some((r) => r.parentId === m.id && r.status === "error"),
      )
      .flatMap((m) => words(m.content));
  const onScreen = () =>
    Object.values(state().messages)
      .filter((m) => m.role === "user")
      .flatMap((m) => words(m.content));
  const canSend = () => {
    const s = state();
    return !s.streaming && !s.loading && !s.loadError;
  };
  const send = () => {
    const text = [...box, `m${++typed}`].join("\n\n");
    box = [];
    here.push(...words(text));
    log.push(`  (${words(text).join(" ")} in ${backend.name(state().chat?.id ?? "new")})`);
    void state().send(text, sel);
  };
  const leave = () => {
    const s = state();
    const temporary = s.chat ? s.chat.temporary : s.temporary;
    // Its end. The user is told that, unless the chat is being kept: then it is lost only if it
    // isn't saved.
    if (temporary) [...here, ...onScreen()].forEach((w) => gone.add(w));
    here = [];
  };
  const go = (id: string) => {
    if (state().chat?.id === id) return;
    leave();
    void state().open(id);
  };
  const goNew = (temporary: boolean) => {
    leave();
    state().newChat({ temporary });
  };
  const keep = () =>
    state()
      .keep()
      .catch(() => {});
  /** The message box takes what comes back. */
  const takeBack = () => {
    const back = state().unsent && state().takeUnsent();
    if (back) box.unshift(back.text);
  };

  const why = () => `order ${seed}:\n${log.join("\n")}\n`;
  const inChats = () =>
    [...backend.chats.values()].flatMap((c) =>
      c.messages.filter((m) => m.role === "user").flatMap((m) => words(String(m.content))),
    );
  const check = () => {
    expect(wrong, `nothing goes to a chat in doubt, ${why()}`).toEqual([]);
    const all = inChats();
    expect(all.length, `sent once, ${why()}${all.join(" ")}\n`).toBe(new Set(all).size);
    for (const c of backend.chats.values()) {
      const parents = c.messages.map((m) => m.parent_id);
      expect(parents, `no branches, ${why()}`).toEqual([
        ...(parents.length ? [null] : []),
        ...c.messages.slice(0, -1).map((m) => m.id),
      ]);
    }
    const s = state();
    if (!s.chat?.temporary) expect(s.keepState, `nothing to keep, ${why()}`).toBeNull();
    if (s.chat?.temporary && !s.keepState) {
      expect(chatHere()?.temporary, `known to be saved, ${why()}`).not.toBe(false);
    }
  };

  // Every third order stays with a temporary chat most of the time.
  const stays = seed % 3 === 0;
  state().newChat({ temporary: stays });
  await calm();
  for (let step = 0; step < 60; step++) {
    const can: [string, () => unknown][] = [];
    const add = (name: string, act: () => unknown, weight = 1) => {
      for (let i = 0; i < weight; i++) can.push([name, act]);
    };
    for (const r of net) {
      if (!r.got) add(`${r.what} gets there`, r.take, 4);
      else if (r.result && !r.heard) add(`${r.what} is answered`, r.reply, 4);
      if (!r.heard) add(`${r.what} is lost`, () => r.lose());
    }
    for (const l of lines.filter((l) => l.open)) {
      if (l.sent < l.reply.events.length) {
        add("an event", () => pump(l, l.sent + 1));
        add("all events", () => pump(l), 2);
      }
      add("the stream breaks off", () => cut(l, new TypeError("network error")));
    }
    for (const c of backend.chats.values()) {
      if (c.preparing) add("it is prepared", c.preparing.go, 2);
      if (c.reply) {
        add("the model writes", () => backend.write(c));
        add("the reply is done", () => backend.end(c), 2);
      }
    }
    const s = state();
    if (canSend()) add("send", send, 4);
    if (s.streaming && !s.stopping) add("stop", () => s.stop());
    if (Object.values(s.messages).some((m) => m.unsure)) add("ask again", () => s.reconnect());
    if (s.chat?.temporary && !s.streaming && !s.keepState) add("keep", () => void keep(), 4);
    const others = [...backend.chats.values()].filter((c) => !c.temporary && c.id !== s.chat?.id);
    if (next() < (stays ? 0.15 : 0.4)) {
      add("go to a chat", () => go(pick(others).id), 2);
      if (s.chat || s.temporary) add("new chat", () => goNew(false));
      if (s.chat || !s.temporary) add("new temporary chat", () => goNew(true));
      add("5 seconds", () => vi.advanceTimersByTimeAsync(5000));
      add("16 seconds", () => vi.advanceTimersByTimeAsync(16_000));
    }
    if (!can.length) add("5 seconds", () => vi.advanceTimersByTimeAsync(5000));
    const [name, act] = pick(can);
    log.push(name);
    await act();
    check();
    await calm();
    takeBack();
    check();
    net = net.filter((r) => !r.heard || !r.result);
  }

  // The network is well again, but what was sent before may never be answered.
  log.push("-- well again");
  healed = true;
  for (const r of net) {
    if (next() < 0.5) r.take();
    if (r.result && !r.heard && next() < 0.5) r.reply();
  }
  /** Wait until nothing goes on. */
  const settle = async () => {
    for (let i = 0; i < 40; i++) {
      for (const c of backend.chats.values()) {
        c.preparing?.go();
        if (c.reply) backend.end(c);
      }
      lines.forEach((l) => pump(l));
      await calm();
      await vi.advanceTimersByTimeAsync(5000);
      await calm();
      takeBack();
      check();
      const s = state();
      if (s.streaming && i > 12) s.stop(); // a user would, in the end
      s.reconnect();
      if (i > 14 && !s.streaming && !s.loading && !s.keepState) return;
    }
    const { streaming, stopping, loading, keepState } = state();
    const now = JSON.stringify({ streaming, stopping, loading, keepState });
    expect.fail(`stuck, ${why()}${now}`);
  };
  if (!state().loading) await settle();
  // Everything that has something to give back is visited.
  const saved = [...backend.chats.values()].filter((c) => !c.temporary).map((c) => c.id);
  for (const id of [...saved, "new", "a"]) {
    log.push(`-- see ${backend.name(id)}`);
    if (id === "new") goNew(false);
    else go(id);
    await settle();
  }
  const shown = Object.values(state().messages);
  const sentHere = shown.filter((m) => m.role === "user" && !m.id.startsWith("tmp-"));
  expect(sentHere.map((m) => m.id).sort(), `all is shown, ${why()}`).toEqual(
    chatHere()!
      .messages.filter((m) => m.role === "user")
      .map((m) => m.id)
      .sort(),
  );
  const count = new Map<string, number>();
  for (const w of [...inChats(), ...box.flatMap(words), ...failed()]) {
    count.set(w, (count.get(w) ?? 0) + 1);
  }
  for (let i = 1; i <= typed; i++) {
    const w = `m${i}`;
    const n = count.get(w) ?? 0;
    if (n !== 1 && !(n === 0 && gone.has(w))) expect.fail(`${w} is there ${n} times, ${why()}`);
  }
  send();
  await settle();
  expect(inChats(), `can go on, ${why()}`).toContain(`m${typed}`);
  return log;
}

describe("messages and keeping chats, in any order", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("nothing is lost, doubled or put in the wrong place", async () => {
    const which = orders(500);
    const seen = await playAll(which, play);
    // All of it came up.
    if (which.many < 500) return;
    for (const s of ["stop", "ask again", "keep", "go to a chat", "it is prepared"]) {
      expect(seen).toContain(s);
    }
    for (const s of ["create", "messages", "withdraw", "load", "stream", "keep", "stop"]) {
      expect(seen).toContain(`${s} is lost`);
    }
  }, 60_000);
});
