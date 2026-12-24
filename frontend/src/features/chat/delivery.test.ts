/**
 * The rules for sending messages and keeping chats, with the real store and a backend in a few
 * lines, whatever order things happen in (see permissions.test.ts):
 *
 * 1. What the user sent is in a chat once, or it is back in the message box or on screen as not
 *    sent, once. Only what was in a temporary chat that was left may be gone.
 * 2. A message follows the one before it, and an edit what the edited one followed.
 * 3. A chat that is saved is never shown as one that will be deleted, and nothing is sent in a
 *    chat while it isn't known whether it was saved.
 * 4. The user is never stuck.
 * 5. A message is in a chat that is saved or not, as the user chose, with the files it had, and
 *    it comes back only where it was written. What is typed meanwhile stays.
 * 6. A reply uses the settings and the folder that the user saw when they sent the message, or
 *    newer ones, and its message says which folder that was. Checking a folder changes neither what
 *    was chosen since nor whether the chat is saved.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ServerMessage } from "@/lib/api";
import { attach, isReady, nothing, takeFile, tooMany } from "@/features/composer/attach";
import { FileError, MAX_FILES, type PendingFile } from "@/lib/files";
import { calm, orders, playAll, random } from "./orders.testing";
import { permissions } from "./permissions";
import { contentText, createChatStore, type Msg, selectPath } from "./store";

let store = createChatStore();
const state = () => store.getState();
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
  /** Uploaded files: their names by id. */
  files: Map<string, string>;
  /** Whether it was made as a temporary one. */
  born: boolean;
  has: Choice;
  /** The last change of its settings. */
  edit: number;
}

/** Settings of a chat: one text, one tool, and the folder. */
interface Choice {
  prompt: string | null;
  web: boolean | null;
  /** In its full form. */
  folder: string | null;
}
const none: Choice = { prompt: null, web: null, folder: null };
/** The full form of a folder: the user gives it as `F1`. One that isn't there is `BAD1`. */
const whole = (folder: string) => folder.toLowerCase();
const isBad = (folder?: string | null) => !!folder && whole(folder).startsWith("bad");
const choiceOf = (from: object): Choice => {
  const { system_prompt, tools, work_dir } = from as {
    system_prompt?: string | null;
    tools?: Record<string, boolean> | null;
    work_dir?: string | null;
  };
  const folder = work_dir ? whole(work_dir) : null;
  return { prompt: system_prompt ?? null, web: tools?.web_search ?? null, folder };
};
/** What the user chose in one chat, one after the other. */
interface Choices {
  made: Choice[];
  /** Going back to what is saved, whatever that is. */
  back: boolean;
}

const no = (status: number, detail: string): Result => ({ status, body: { detail } });

/** Does what the backend does with chats and messages. */
class Backend {
  wrong: string[] = [];
  /** Called with each message that gets there. */
  arrived: (c: Chat, m: ServerMessage, files: string[], used: Choice) => void = () => {};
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
    const more = {
      files: new Map<string, string>(),
      born: temporary,
      has: none,
      edit: 0,
    };
    this.chats.set(id, { ...chat, ...more, reply: null, preparing: null, attempt: 0 });
  }
  private json(c: Chat) {
    return {
      ...{ id: c.id, title: "T", endpoint_id: "ep1", model_id: "m1", system_prompt: c.has.prompt },
      ...{
        params: {},
        tools: c.has.web === null ? null : { web_search: c.has.web },
        skills: null,
        allow_tools: [],
        pinned: false,
        work_dir: c.has.folder,
      },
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
    if (what === "check") {
      const path = String(body.path);
      if (isBad(path)) return done(no(422, "There is no such folder"));
      return done({ status: 200, body: { path: whole(path) } });
    }
    if (what === "create") {
      if (body.temporary && body.work_dir) this.wrong.push("a temporary chat with a folder");
      if (isBad(body.work_dir as string)) return done(no(422, "There is no such folder"));
      const made = String(body.new_id);
      this.add(made, !!body.temporary);
      this.chats.get(made)!.has = choiceOf(body);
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
        const files = (body.attachments ?? []) as string[];
        if (files.length > 20) return done(no(422, "At most 20"));
        const missing = files.some((f) => !c.files.has(f));
        if (missing) this.wrong.push("a message was sent with a file that its chat doesn't have");
        if (missing) return done(no(422, "Attachment not found in this chat"));
        // Such as an endpoint that was deleted.
        if (this.next() < 0.1) return done(no(404, "Endpoint not found"));
        const used = c.has;
        const go = () => {
          c.preparing = null;
          const late = refuse();
          if (late) return done(late);
          const user = this.message(named, parent, "user", String(body.content));
          this.arrived(
            c,
            user,
            files.map((f) => c.files.get(f)!),
            used,
          );
          if (files.length) {
            user.content = [
              { type: "text", text: String(body.content) },
              ...files.map((id) => ({ type: "attachment", id, name: c.files.get(id)! })),
            ] as never;
          }
          c.messages.push(user);
          const r = `r${++this.ids}`;
          const answer = this.message(r, named, "assistant", "");
          answer.stats!.folder = used.folder ?? "";
          c.messages.push(answer);
          const start = { message_id: r, parent_id: named, model: "m1", folder: used.folder ?? "" };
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
      case "settings": {
        const { n } = body.edit as { n: number };
        if (n < c.edit) return done(no(409, "Changed again since"));
        if (isBad(body.work_dir as string)) return done(no(422, "There is no such folder"));
        const luck = this.next();
        if (luck < 0.2) return done(no(500, "Oops"));
        c.edit = n;
        const now = choiceOf(body);
        c.has = {
          prompt: "system_prompt" in body ? now.prompt : c.has.prompt,
          web: "tools" in body ? now.web : c.has.web,
          folder: "work_dir" in body ? now.folder : c.has.folder,
        };
        return done(luck < 0.35 ? no(500, "Oops") : { status: 200, body: this.json(c) });
      }
      case "attachments": {
        if (this.next() < 0.2) return done(no(413, "Too big"));
        const file = `f${++this.ids}`;
        c.files.set(file, String(body.name));
        const meta = { type: "attachment", id: file, name: body.name, mime: body.mime, size: 1 };
        return done({ status: 201, body: meta });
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
    c.messages.at(-1)!.stats = {
      ...c.messages.at(-1)!.stats,
      status: why === "stop" ? "done" : "stopped",
    };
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

const words = (text: ServerMessage["content"]): string[] => contentText(text).match(/m\d+/g) ?? [];
const same = (a: Choice, b: Choice) =>
  a.prompt === b.prompt && a.web === b.web && a.folder === b.folder;
const isTemp = (m: Msg) => m.id.startsWith("tmp-");

/** What the user wants with a message, by its last word. */
interface Wish {
  /** In a chat that isn't saved. */
  temporary: boolean;
  /** The chat it was written in; null: a new one. */
  chatId: string | null;
  /** The view it was written in. */
  place: number;
  files: string[];
  /** What it should follow; undefined: the newest message. */
  parent?: string | null;
  /** What the user had chosen, and since when. */
  choices: Choices;
  from: number;
}

async function play(seed: number) {
  permissions.reset();
  store = createChatStore();
  const next = random(seed);
  const pick = <T>(list: T[]): T => list[Math.floor(next() * list.length)]!;
  const log: string[] = [];
  const backend = new Backend(next);
  const { wrong } = backend;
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
    const checks = url === "/api/folders/check";
    if (!checks && (!url.startsWith("/api/chats") || (!id && method === "GET"))) {
      return Promise.resolve(Response.json([]));
    }
    const plain = method === "PATCH" ? "settings" : "load";
    const what = checks
      ? "check"
      : !id
        ? "create"
        : method === "DELETE"
          ? "discard"
          : rest || plain;
    const body = typeof init.body === "string" ? JSON.parse(init.body) : {};
    const { chat, keepState, place } = state();
    if (what === "create") {
      const list = here();
      begun = { id: body.new_id, place };
      log.push(`  (${backend.name(body.new_id)} is asked for)`);
      byChat.set(body.new_id, { made: [list.made.at(-1)!], back: false });
    }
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
          if (checks) unchecked.add(body.path);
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

  /** Folders that the user hears about when they send something. */
  const unchecked = new Set<string>();
  /** The user's choices by chat, and for a new chat by its place. */
  const byChat = new Map<string, Choices>();
  const byPlace = new Map<number, Choices>();
  /** The last new chat. */
  let begun = { id: "", place: -1 };
  const listIn = <K>(map: Map<K, Choices>, key: K) => {
    if (!map.has(key)) map.set(key, { made: [none], back: false });
    return map.get(key)!;
  };
  function here(): Choices {
    const { chat, place } = state();
    if (!chat) return listIn(byPlace, place);
    // The new chat on screen has got its chat.
    if (byPlace.has(place)) byChat.set(chat.id, byPlace.get(place)!);
    return listIn(byChat, chat.id);
  }

  // --- the user -------------------------------------------------------------------------

  /** What is in the message box: `words(typed().text)`. */
  const typed = () => state().typed;
  let sent = 0;
  let madeFiles = 0;
  const wishes = new Map<string, Wish>();
  /** What the user left in a message box. */
  const dropped: string[] = [];
  /** What may be gone. */
  const gone = new Set<string>();
  const chatHere = () => backend.chats.get(state().chat?.id ?? "");
  const all = () => Object.values(state().messages);
  const isFailed = (m: Msg) => all().some((r) => r.parentId === m.id && r.status === "error");
  /** Shown as not sent, for certain or not. */
  const failed = () => all().filter((m) => m.role === "user" && isTemp(m) && isFailed(m));
  const canSend = () => {
    const s = state();
    return !s.streaming && !s.loading && !s.loadError;
  };
  const canAdd = () => isReady({ ...typed(), text: "x" });
  const isTemporary = () => {
    const s = state();
    return s.chat ? s.chat.temporary : s.temporary;
  };
  const note = (text: string, files: string[], more: Partial<Wish> = {}) => {
    const { chat, place } = state();
    const choices = here();
    const wish = {
      ...{ temporary: isTemporary(), chatId: chat?.id ?? null, place, files },
      ...{ choices, from: choices.made.length - 1, ...more },
    };
    wishes.set(words(text).at(-1)!, wish);
    const where = `${backend.name(chat?.id ?? "new")}${wish.temporary ? ", temporary" : ""}`;
    log.push(`  (${words(text).join(" ")} in ${where}, files: ${files.join(" ")})`);
  };
  backend.arrived = (c, m, files, used) => {
    const wish = wishes.get(words(m.content).at(-1)!)!;
    if (wish.temporary ? !c.born : c.temporary) {
      wrong.push(`${words(m.content)} is in a chat that is ${wish.temporary ? "" : "not "}saved`);
    }
    const known = wish.chatId === null ? !["a", "b"].includes(c.id) : wish.chatId === c.id;
    if (!known) wrong.push(`${words(m.content)} is in another chat`);
    if (files.join() !== wish.files.join()) wrong.push(`files ${files}, not ${wish.files}`);
    const { choices, from } = wish;
    const fits = choices.made.slice(from).some((w) => same(w, used));
    if (!fits && !choices.back) {
      const wanted = JSON.stringify(choices.made.slice(from));
      wrong.push(`the reply uses other settings: ${JSON.stringify(used)}, not ${wanted}`);
    }
    const parent = wish.parent === undefined ? (c.messages.at(-1)?.id ?? null) : wish.parent;
    if (m.parent_id !== parent) wrong.push(`${words(m.content)} is on another branch`);
  };
  /** What a message sent now follows, if that isn't the newest one. */
  const after = (): Partial<Wish> => {
    const { messages, leafId } = state();
    const above = messages[messages[leafId ?? ""]?.parentId ?? ""];
    const wish = above && isTemp(above) && wishes.get(words(above.content).at(-1)!);
    return wish && wish.parent !== undefined ? { parent: wish.parent } : {};
  };
  const type = (more: string) => {
    const { place, type } = state();
    type(place, (t) => ({ ...t, text: [t.text, more].filter(Boolean).join("\n\n") }));
  };
  /** The files that belong in the message box on screen. */
  let picked: string[] = [];
  const lose = (name: string) => void (picked = picked.filter((n) => n !== name));
  /** Files being read. */
  let reads: { ok: () => void; fail: () => void }[] = [];
  const pickFiles = () => {
    // Now and then as many as there can be.
    const many = next() < 0.1 ? 10 : 1 + Math.floor(next() * 2);
    const files = Array.from({ length: many }, () => new File(["x"], `file${++madeFiles}`));
    if (typed().files.length + typed().reading.length + many > 10) return; // as many as there can be
    picked.push(...files.map((f) => f.name));
    const { place, type } = state();
    const read = (f: File, _: unknown, signal?: AbortSignal) =>
      new Promise<PendingFile>((yes, no) => {
        signal?.addEventListener("abort", () => {
          if (!reads.includes(r)) return; // it was over
          reads = reads.filter((x) => x !== r);
          if (state().place === place) lose(f.name); // it took too long, or was taken out
        });
        const r = {
          ok: () => {
            reads = reads.filter((x) => x !== r);
            const { name } = f;
            const more = { mime: "text/plain", size: 1, data: "eA==", isImage: false };
            yes({ key: `key-${name}`, name, ...more });
          },
          fail: () => {
            reads = reads.filter((x) => x !== r);
            if (state().place === place) lose(f.name);
            no(new FileError("Can't read it"));
          },
        };
        reads.push(r);
      });
    void attach(files, (change) => type(place, change), null, read);
  };
  const takeOut = () => {
    const { key, name } = pick([...typed().files, ...typed().reading]);
    lose(name);
    takeFile(typed(), key, (change) => state().type(state().place, change));
  };
  let prompts = 0;
  const change = () => {
    const list = here();
    const now = choiceOf(state().chat ?? state().draft);
    const text = next() < 0.5;
    const wanted = text ? { ...now, prompt: `p${++prompts}` } : { ...now, web: !now.web };
    log.push(`  (${JSON.stringify(wanted)})`);
    list.made.push(wanted);
    void state().update(
      text ? { system_prompt: wanted.prompt } : { tools: { web_search: wanted.web! } },
    );
  };
  let folders = 0;
  const setFolder = (path: string | null) => {
    const list = here();
    log.push(`  (folder ${path})`);
    list.made.push({ ...list.made.at(-1)!, ...choiceOf(state().chat ?? state().draft) });
    list.made.at(-1)!.folder = path && whole(path);
    state().setFolder(path);
  };
  /** What a new chat should be. */
  let asTemporary = seed % 3 === 0;
  const switchTemporary = () => {
    const list = here();
    const on = !state().temporary;
    if (on) list.made.push({ ...list.made.at(-1)!, folder: null });
    asTemporary = on;
    state().setTemporary(on);
  };
  /** As the message box does: it is empty before the message is sent. */
  const send = (more = `m${++sent}`) => {
    type(more);
    const { text, files } = typed();
    if (files.length > MAX_FILES) wrong.push("a message can be sent with too many files");
    state().type(state().place, () => nothing());
    picked = [];
    note(
      text,
      files.map((f) => f.name),
      after(),
    );
    void state().send(text, sel, files);
  };
  const edit = (m: Msg) => {
    const old = wishes.get(words(m.content).at(-1)!)!;
    const fresh = isTemp(m) && old.parent === undefined;
    if (isTemp(m)) words(m.content).forEach((w) => gone.add(w)); // this is instead of it
    const text = `m${++sent}`;
    note(text, old.files, fresh ? {} : { parent: isTemp(m) ? old.parent : m.parentId });
    void state().edit(m.id, text, sel);
  };
  const leave = () => {
    const { streaming, chat: got, place: now } = state();
    // A message is on its way to a chat that isn't there yet, with all that was chosen.
    if (streaming && !got && begun.place === now) byChat.set(begun.id, listIn(byPlace, now));
    dropped.push(...words(typed().text));
    picked = [];
    // Its end. The user is told that, unless the chat is being kept: then it is lost only if it
    // isn't saved.
    const { place, chat } = state();
    for (const [w, wish] of wishes) {
      const here = wish.place === place || (!!chat && wish.chatId === chat.id);
      if (wish.temporary && here) gone.add(w);
    }
    if (isTemporary()) all().forEach((m) => words(m.content).forEach((w) => gone.add(w)));
  };
  const go = (id: string) => {
    if (state().chat?.id === id) return;
    log.push(`  (${backend.name(id)})`);
    leave();
    void state().open(id);
  };
  const goNew = (temporary: boolean) => {
    leave();
    asTemporary = temporary;
    state().newChat({ temporary });
  };
  const keep = () =>
    state()
      .keep()
      .catch(() => {});
  /** The message box takes what comes back. */
  const takeBack = () => {
    const back = state().unsent && state().takeUnsent();
    if (!back) return;
    const { chat, place } = state();
    picked.unshift(...back.files.map((f) => f.name));
    for (const w of words(back.text)) {
      const wish = wishes.get(w);
      const home = !wish || wish.place === place || wish.chatId === (chat?.id ?? null);
      if (!home && (wish.chatId || ["a", "b"].includes(chat?.id ?? ""))) {
        wrong.push(`${w} came back in another chat`);
      }
    }
    state().type(place, (cur) => ({
      ...cur,
      text: [back.text, cur.text].filter(Boolean).join("\n\n"),
      files: [...back.files, ...cur.files],
    }));
  };

  const why = () => `order ${seed}:\n${log.join("\n")}\n`;
  const inChats = () =>
    [...backend.chats.values()].flatMap((c) =>
      c.messages.filter((m) => m.role === "user").flatMap((m) => words(m.content)),
    );
  const check = (calm = true) => {
    if (wrong.length) expect.fail(`${wrong[0]!.replace(/m\d+,?/g, "m")}, ${why()}${wrong}`);
    const there = inChats();
    expect(there.length, `sent once, ${why()}${there.join(" ")}\n`).toBe(new Set(there).size);
    const s = state();
    const inBox = [...s.typed.files, ...s.typed.reading].map((f) => f.name);
    // What was read is there a moment later.
    if (calm) {
      const stay = `files stay where they were picked, ${why()}`;
      expect([...inBox].sort(), stay).toEqual([...picked].sort());
      const names = s.typed.files.map((f) => f.name);
      expect(names, `in that order, ${why()}`).toEqual(picked.filter((n) => names.includes(n)));
    }
    if (!s.chat && !s.loading && !s.loadError)
      expect(s.temporary, `saved or not, as chosen, ${why()}`).toBe(asTemporary);
    for (const m of chatHere()?.messages ?? []) {
      const seen = s.messages[m.id];
      if (seen && m.role === "assistant" && !s.loading) {
        expect(seen.folder, `replies say where they work, ${why()}`).toBe(m.stats!.folder);
      }
    }
    if (!s.loading && !s.loadError) {
      const list = here();
      const shown = choiceOf(s.chat ?? s.draft);
      if (list.back && !s.unsaved?.saving) {
        list.back = !!s.unsaved; // it failed
        if (!list.back) list.made.push(shown);
      }
      if (!list.back) expect(shown, `settings stay as chosen, ${why()}`).toEqual(list.made.at(-1));
      const c = chatHere();
      if (c && !s.unsaved) expect(shown, `settings are saved, ${why()}`).toEqual(c.has);
    }
    if (!s.chat?.temporary) expect(s.keepState, `nothing to keep, ${why()}`).toBeNull();
    if (s.chat?.temporary && !s.keepState) {
      expect(chatHere()?.temporary, `known to be saved, ${why()}`).not.toBe(false);
    }
  };

  // Every third order stays with a temporary chat most of the time.
  const stays = seed % 3 === 0;
  state().newChat({ temporary: stays });
  await calm();
  for (let step = 0; step < 90; step++) {
    const can: [string, () => unknown][] = [];
    const add = (name: string, act: () => unknown, weight = 1) => {
      for (let i = 0; i < weight; i++) can.push([name, act]);
    };
    for (const r of net) {
      if (!r.got) add(`${r.what} gets there`, r.take, 4);
      else if (r.result && !r.heard) add(`${r.what} is answered`, r.reply, 4);
      if (!r.heard) add(`${r.what} is lost`, () => r.lose(), r.what === "stream" ? 4 : 1);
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
    if (canSend() && canAdd()) add("send", () => send(), 4);
    for (const r of reads) {
      add("a file is read", r.ok, 2);
      add("a file can't be read", r.fail);
    }
    // One batch is read one by one, so this takes a few turns.
    const readAll = async () => {
      for (let i = 0; i < 20 && reads.length; i++) {
        reads.forEach((r) => r.ok());
        await calm();
      }
    };
    if (reads.length) add("all files are read", readAll, 4);
    if (!s.loading && !s.loadError) {
      add("pick files", pickFiles, 2);
      if (picked.length) add("take a file out", takeOut, tooMany(s.typed) ? 3 : 1);
      if (tooMany(s.typed)) log.push("too many files");
      add("change settings", change, 2);
      if (!isTemporary()) {
        const path = next() < 0.3 ? `BAD${++folders}` : `F${++folders}`;
        add("pick a folder", () => setFolder(path), 2);
        if (choiceOf(s.chat ?? s.draft).folder) add("clear the folder", () => setFolder(null));
      }
    }
    if (s.unsaved?.error && !s.unsaved.saving) {
      add("save them again", () => s.retrySettings(), 3);
      add("go back to those saved", () => {
        here().back = true;
        s.retrySettings(true);
      });
    }
    if (canSend()) {
      // One that is on screen; more often one that wasn't sent.
      const path = selectPath(s).filter((m) => m.role === "user");
      const bad = path.filter((m) => isTemp(m) && isFailed(m));
      if (bad.length) add("edit what wasn't sent", () => edit(pick(bad)), 3);
      if (path.length) add("edit", () => edit(pick(path)));
      add("type", () => type(`m${++sent}`));
    }
    if (!s.chat && !s.loading && !s.loadError && !all().length) {
      add("switch temporary", switchTemporary, s.typed.text ? 4 : 1);
    }
    if (s.streaming && !s.stopping) add("stop", () => s.stop());
    if (Object.values(s.messages).some((m) => m.unsure)) {
      add("ask again", () => s.reconnect(), 4);
    }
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
    check(false);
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
      reads.forEach((r) => r.ok());
      while (tooMany(typed())) takeOut(); // the box says so
      // The user sees why it can't be used.
      if (!s.loading && !s.loadError && isBad(choiceOf(s.chat ?? s.draft).folder)) {
        if (!s.chat && i > 5 && !unchecked.has(s.draft.work_dir!)) {
          expect(s.folderErr, `says why it can't be used, ${why()}`).toBeTruthy();
        }
        if (i > 5) setFolder(null);
      } else if (s.unsaved?.error && !s.unsaved.saving) s.retrySettings();
      if (i > 14 && !s.streaming && !s.loading && !s.keepState && !s.unsaved) return;
    }
    const { streaming, stopping, loading, keepState } = state();
    const now = JSON.stringify({ streaming, stopping, loading, keepState });
    expect.fail(`stuck, ${why()}${now}`);
  };
  if (!state().loading) await settle();
  // Everything that has something to give back is visited.
  const saved = [...backend.chats.values()].filter((c) => !c.temporary).map((c) => c.id);
  /** On screen as not sent, at the last look. */
  const left = new Map<string, string[]>();
  for (const id of [...saved, "new", "a"]) {
    log.push(`-- see ${backend.name(id)}`);
    if (id === "new") goNew(false);
    else go(id);
    await settle();
    left.set(
      id,
      failed().flatMap((m) => words(m.content)),
    );
  }
  const shown = all();
  const sentHere = shown.filter((m) => m.role === "user" && !m.id.startsWith("tmp-"));
  expect(sentHere.map((m) => m.id).sort(), `all is shown, ${why()}`).toEqual(
    chatHere()!
      .messages.filter((m) => m.role === "user")
      .map((m) => m.id)
      .sort(),
  );
  const count = new Map<string, number>();
  for (const w of [
    ...inChats(),
    ...dropped,
    ...words(typed().text),
    ...[...left.values()].flat(),
  ]) {
    count.set(w, (count.get(w) ?? 0) + 1);
  }
  for (let i = 1; i <= sent; i++) {
    const w = `m${i}`;
    const n = count.get(w) ?? 0;
    if (n !== 1 && !(n === 0 && gone.has(w))) expect.fail(`${w} is there ${n} times, ${why()}`);
  }
  for (let i = 0; i < 9 && !inChats().includes("m0"); i++) {
    const back = failed().find((m) => words(m.content).includes("m0"));
    if (back) void state().edit(back.id, "m0", sel);
    else send(words(typed().text).includes("m0") ? "" : "m0");
    await settle();
  }
  expect(inChats(), `can go on, ${why()}`).toContain("m0");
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
    const files = ["pick files", "a file is read", "a file can't be read", "change settings"];
    files.push("save them again", "go back to those saved", "pick a folder", "clear the folder");
    const own = ["type", "edit", "edit what wasn't sent", "switch temporary", ...files];
    own.push("too many files");
    for (const s of ["stop", "ask again", "keep", "go to a chat", "it is prepared", ...own]) {
      expect(seen).toContain(s);
    }
    for (const s of [
      "create",
      "check",
      "attachments",
      "messages",
      "withdraw",
      "load",
      "stream",
      "keep",
      "stop",
    ]) {
      expect(seen).toContain(`${s} is lost`);
    }
  }, 60_000);
});
