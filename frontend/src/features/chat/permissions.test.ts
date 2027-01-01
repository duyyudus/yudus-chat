/**
 * The rules of permissions.ts, with the real store and a backend in a few lines, whatever order
 * things happen in: requests that arrive late, answers that are late or lost, a stream that breaks
 * off and begins the reply again, the user leaving and coming back, a file that changes so that a
 * call asks again. Each number is another order; one that fails does so every time.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ServerMessage } from "@/lib/api";
import { calm, orders, playAll, random } from "./orders.testing";
import { autoFor, Permissions, permissions, toolOf } from "./permissions";
import { useChat } from "./store";

const state = () => useChat.getState();
const TOOL = "y";
const OTHER = "z";
const CALLS = 6;

type Ev = [string, Record<string, unknown>];

/** Does what the backend does with a chat whose reply makes CALLS calls of a tool that asks. */
class Backend {
  /** What its tools may do. In Auto, every call here is one the model asks about. */
  allow: string[] = [];
  asking: { id: string; always_id: string } | null = null;
  over = false;
  events: Ev[] = [["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }]];
  /** The file the open question is about has changed. */
  changed = false;
  /** Which calls ran, and whether the user had allowed each: once, or by a standing grant. */
  ran: string[] = [];
  private call = 0;
  private n = 0;
  private ids = 0;

  constructor(private onEvent: () => void) {
    this.next();
  }
  get allowed() {
    return this.allow.includes(TOOL);
  }
  private emit(...e: Ev) {
    this.events.push(e);
    this.onEvent();
  }
  private status(status: string, more = {}) {
    this.emit("tool_status", { call_id: `t${this.call}`, status, ...more });
  }
  private ask() {
    const id = `q${++this.ids}`;
    this.asking = { id, always_id: id };
    this.status("needs_approval", { approval_id: id });
  }
  private next() {
    for (;;) {
      if (this.call === CALLS) {
        this.over = true;
        this.emit("done", { finish_reason: "stop" });
        return;
      }
      this.call += 1;
      const named = { round: this.call - 1, call_id: `t${this.call}`, name: TOOL, arguments: {} };
      this.emit("tool_call", named);
      if (!this.allowed) return this.ask();
      this.finish(true);
    }
  }
  private finish(ok: boolean) {
    if (ok) {
      this.status("running");
      this.ran.push(`t${this.call}`);
    }
    const result = { call_id: `t${this.call}`, ok, summary: "", meta: {}, duration_ms: 1 };
    this.emit("tool_result", { ...result, status: ok ? "done" : "skipped" });
  }
  settings() {
    return {
      ...{ id: "b", title: "B", endpoint_id: "ep1", model_id: "m1", system_prompt: null },
      ...{ params: {}, tools: null, skills: null, pinned: false, work_dir: null },
      ...{ active_leaf_id: "a1", temporary: false, created_at: "", updated_at: "" },
      allow_tools: [...this.allow],
      as_of: { run: "r", n: ++this.n },
      asking: this.asking ? [{ ...this.asking }] : [],
    };
  }
  full() {
    const m = { reasoning: null, created_at: "2026-12-23T10:00:00Z" };
    const calls = Array.from({ length: this.call }, (_, i) => {
      const now = i + 1 === this.call && this.asking ? "needs_approval" : "done";
      return { id: `t${i + 1}`, name: TOOL, arguments: {}, status: now };
    });
    const reply = {
      ...{ ...m, id: "a1", parent_id: "u1", role: "assistant", content: "", model_id: "m1" },
      stats: { status: this.over ? "done" : "streaming" },
      tool_calls: calls.map((c) => ({ content: "", calls: [c] })),
    };
    const user = { ...m, id: "u1", parent_id: null, role: "user", content: "go", model_id: null };
    return {
      ...this.settings(),
      messages: [{ ...user, stats: null }, reply] as unknown as ServerMessage[],
      generating: !this.over,
      generating_id: this.over ? null : "a1",
    };
  }
  answer(b: Record<string, unknown>): [number, unknown] {
    const q = this.asking;
    if (!q || b.call_id !== `t${this.call}`) return [404, { detail: "Nothing waits" }];
    if (b.approval_id !== q.id) return [409, { detail: "It has changed" }];
    if (b.always && b.always_id !== q.always_id) return [409, { detail: "Set to ask again" }];
    this.asking = null;
    if (b.always) this.permit([TOOL]);
    const chat = b.always ? { chat: this.settings() } : {};
    if (!b.approve) this.finish(false);
    else {
      this.status("queued");
      if (this.changed) {
        this.changed = false;
        this.status("running");
        if (!this.allowed) {
          this.ask();
          return [200, { ok: true, tool: TOOL, ...chat }];
        }
      }
      this.finish(true);
    }
    this.next();
    return [200, { ok: true, tool: TOOL, ...chat }];
  }
  /** The newest change of the permissions so far. */
  newest = 0;
  patch(b: Record<string, unknown>): [number, unknown] {
    const { n } = b.edit as { n: number };
    if (n < this.newest && !b.ask_tools) return [409, { detail: "Changed again since" }];
    this.newest = Math.max(n, this.newest);
    if (b.ask_tools) return [200, this.askAgain()];
    const permits = b.permit_tools as string[];
    this.permit(permits);
    if (permits.includes(autoFor(TOOL))) this.renew();
    return [200, this.settings()];
  }
  private permit(tools: string[]) {
    const names = tools.map(toolOf);
    this.allow = [...this.allow.filter((t) => !names.includes(toolOf(t))), ...tools];
  }
  askAgain() {
    this.allow = this.allow.filter((t) => toolOf(t) !== TOOL);
    this.renew();
    return this.settings();
  }
  /** An "Always allow" that is on its way doesn't count any more. */
  private renew() {
    if (this.asking) {
      this.asking.always_id = `w${++this.ids}`;
      const { id, always_id } = this.asking;
      this.status("needs_approval", { approval_id: id, always_id });
    }
  }
}

/** A request on its way: it gets there with `take`, and its answer back with `reply`. */
interface Sent {
  what: string;
  body: Record<string, unknown>;
  taken?: [number, unknown];
  heard: boolean;
  take: () => void;
  reply: () => void;
  lose: () => void;
}

async function play(seed: number) {
  permissions.reset();
  useChat.setState({ chat: null, answers: {} });
  state().newChat();
  const next = random(seed);
  const pick = <T>(list: T[]): T => list[Math.floor(next() * list.length)]!;
  const log: string[] = [];
  let net: Sent[] = [];
  let healed = false;
  let late = false;
  type Line = { sent: number; to: ReadableStreamDefaultController; open: boolean };
  let lines: Line[] = [];
  const pump = (l: Line, upTo = Infinity) => {
    while (l.open && l.sent < Math.min(backend.events.length, upTo)) {
      const [e, d] = backend.events[l.sent++]!;
      l.to.enqueue(new TextEncoder().encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`));
      if (e === "done") {
        l.open = false;
        l.to.close();
      }
    }
  };
  const backend = new Backend(() => healed && lines.forEach((l) => pump(l)));

  const handle = (what: string, body: Record<string, unknown>): [number, unknown] => {
    if (what === "GET b") return [200, backend.full()];
    if (what === "PATCH b") return backend.patch(body);
    if (what === "answer") return backend.answer(body);
    return [200, { state: "here" }];
  };
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    if (url.includes("/stream")) {
      if (backend.over) return Promise.resolve(Response.json({ detail: "No" }, { status: 404 }));
      const body = new ReadableStream({
        start(to) {
          const line = { sent: 0, to, open: true };
          lines.push(line);
          if (healed) queueMicrotask(() => pump(line));
        },
        cancel: () => void (lines = lines.filter((l) => l.open)),
      });
      init.signal?.addEventListener("abort", () => lines.forEach((l) => (l.open = false)));
      return Promise.resolve(new Response(body));
    }
    if (url === "/api/chats/a") {
      const a = { ...backend.settings(), as_of: undefined };
      const empty = { id: "a", allow_tools: [], asking: [], active_leaf_id: null, messages: [] };
      return Promise.resolve(Response.json({ ...a, ...empty, generating: false }));
    }
    if (!url.startsWith("/api/chats/b")) return Promise.resolve(Response.json([]));
    const what = url.endsWith("/tool-approval") ? "answer" : `${method} ${url.slice(11)}`;
    const body = typeof init.body === "string" ? JSON.parse(init.body) : {};
    return new Promise<Response>((yes, no) => {
      const s: Sent = {
        ...{ what, body, heard: false },
        take() {
          // Given up as lost, so the app looked at the settings: it can't know of this. The tool
          // stays listed though it asks again, never the other way round.
          if (s.heard && !s.taken && body.ask_tools) late = true;
          s.taken ??= handle(what, body);
        },
        reply() {
          s.heard = true;
          yes(Response.json(s.taken![1], { status: s.taken![0] }));
        },
        lose() {
          s.heard = true;
          no(new TypeError("Failed to fetch"));
        },
      };
      init.signal?.addEventListener("abort", s.lose);
      if (healed) {
        s.take();
        s.reply();
      } else net.push(s);
    });
  });

  const here = () => state().chat?.id === "b";
  const card = () => {
    const calls = Object.values(state().messages).flatMap((m) => m.rounds.flatMap((r) => r.calls));
    const call = calls.find((c) => c.status === "needs_approval" && c.approvalId);
    const sent = call && state().answers[call.approvalId!];
    return call && (!sent || sent.state === "open") ? call : null;
  };
  const shown = () => [...(state().chat?.allow_tools ?? []), ...state().maybeAllowed];
  const listed = () => shown().some((t) => toolOf(t) === TOOL);
  /** What may never be otherwise. */
  const check = () => {
    if (!here()) return;
    const mayYet = net.some(
      (s) =>
        s.what === "answer" &&
        !s.taken &&
        s.body.always &&
        s.body.always_id === backend.asking?.always_id,
    );
    const mayGrant = net
      .filter((s) => !s.taken && s.body.permit_tools)
      .filter((s) => (s.body.edit as { n: number }).n > backend.newest)
      .flatMap((s) => s.body.permit_tools as string[]);
    const may = [...backend.allow, ...(mayYet ? [TOOL] : []), ...mayGrant];
    const why = `can be taken back (order ${seed}):\n${log.join("\n")}`;
    expect(shown(), why).toEqual(expect.arrayContaining(may));
  };

  void state().open("b");
  await calm();
  for (let step = 0; step < 60; step++) {
    const can: [string, () => unknown][] = [];
    const add = (name: string, act: () => unknown, weight = 1) => {
      for (let i = 0; i < weight; i++) can.push([name, act]);
    };
    for (const s of net) {
      if (!s.taken) add(`${s.what} gets there`, s.take, 2);
      else if (!s.heard) add(`${s.what} is answered`, s.reply, 2);
      if (!s.heard) add(`${s.what} is lost`, s.lose);
    }
    for (const l of lines.filter((l) => l.open)) {
      if (l.sent < backend.events.length) {
        add("an event", () => pump(l, l.sent + 1), 2);
        add("all events", () => pump(l), 2);
      }
      add("the stream breaks off", () => {
        l.open = false;
        l.to.error(new TypeError("network error"));
      });
    }
    const call = here() ? card() : null;
    if (call) {
      add("Always", () => void state().answerTool(call.id, true, true), 4);
      add("Run", () => void state().answerTool(call.id, true), 2);
      add("Skip", () => void state().answerTool(call.id, false));
    }
    if (here() && listed()) {
      add(
        "Ask again",
        () =>
          void state()
            .update({ ask_tools: [TOOL] })
            .catch(() => {}),
        4,
      );
    }
    const permit = (name: string, tools: string[], weight = 1) => {
      if (!here() || tools.every((t) => shown().includes(t))) return;
      const act = () => state().update({ permit_tools: tools });
      add(name, () => void act().catch(() => {}), weight);
    };
    permit("Allow", [TOOL], 2);
    permit("Auto", [autoFor(TOOL)], 2);
    permit("Allow all", [TOOL, OTHER]);
    permit("Auto for all", [autoFor(TOOL), autoFor(OTHER)]);
    if (here()) add("leave", () => state().open("a"));
    else add("come back", () => void state().open("b"), 4);
    if (backend.asking && !backend.changed) add("the file changes", () => (backend.changed = true));
    add("5 seconds", () => vi.advanceTimersByTimeAsync(5000));
    add("16 seconds", () => vi.advanceTimersByTimeAsync(16_000));
    const [name, act] = pick(can);
    log.push(name);
    await act();
    check(); // also before the app has heard of it
    await calm();
    check();
    net = net.filter((s) => !s.heard || !s.taken); // what was given up can still get there
  }

  // The network is well again, but what was sent before may never be answered.
  healed = true;
  const why = () => `in the end (order ${seed}):\n${log.join("\n")}`;
  for (const s of net) {
    if (next() < 0.5) s.take();
    if (!s.heard && s.taken && next() < 0.5) s.reply();
  }
  for (let i = 0; i < 40; i++) {
    lines.forEach((l) => pump(l));
    await calm();
    if (!here()) {
      await state().open("a"); // also if loading it hangs: the user can go elsewhere
      void state().open("b");
    }
    await vi.advanceTimersByTimeAsync(5000);
    await calm();
    check();
    state().reconnect();
    await calm();
    if (!here()) continue;
    // By then whatever was never answered is given up, and has been looked at.
    const settled = i >= 8;
    const sure = settled && !late && !state().maybeAllowed.length;
    if (sure) expect(state().chat!.allow_tools, why()).toEqual(backend.allow);
    if (backend.over && settled) break;
    const call = card();
    if (call) await state().answerTool(call.id, true); // the user is never stuck
  }
  expect(backend.over, `every question can be answered, ${why()}`).toBe(true);
  expect(state().maybeAllowed, why()).toEqual([]);
  expect(new Set(backend.ran).size, `nothing ran twice, ${why()}`).toBe(backend.ran.length);
  await calm();
  return log;
}

describe("what the backend said", () => {
  const said = (n: number, asking: string[] = [], allow: string[] = []) => {
    const chat = { ...new Backend(() => {}).settings(), allow_tools: allow };
    const as_of = { run: "r", n };
    return { ...chat, as_of, asking: asking.map((id) => ({ id, always_id: id })) };
  };
  const always = { chatId: "b", callId: "t1", question: "q1", always: "q1", tool: TOOL };

  it("tells nothing of an answer if it was asked for before that", () => {
    const p = new Permissions();
    const early = p.now();
    const a = p.send(always)!;
    p.learn(said(1), early); // from before the question
    expect([p.maybe("b"), a.state]).toEqual([[TOOL], "sending"]);
    p.learn(said(2), p.now());
    expect([p.maybe("b"), a.state]).toEqual([[], "taken"]);
  });

  it("lets a lost answer be given again only if it was asked for after that", () => {
    const p = new Permissions();
    const a = p.send(always)!;
    const early = p.now();
    p.lost(a, "No");
    p.learn(said(1, ["q1"]), early); // it may have got there since
    expect(a.state).toBe("checking");
    expect(p.send(always)).toBeNull();
    expect(p.isMarked("b")).toBe(true);
    p.learn(said(2, ["q1"]), p.now());
    expect([a.state, p.isMarked("b"), p.maybe("b")]).toEqual(["open", false, [TOOL]]);
    expect(p.send(always)).not.toBeNull();
  });

  it("counts by when it was so, not by when it came, until the app starts anew", () => {
    const p = new Permissions();
    p.learn(said(5, [], [TOOL]), p.now());
    expect(p.learn(said(4), p.now()).allow_tools).toEqual([TOOL]);
    const restarted = { ...said(1), as_of: { run: "s", n: 1 } };
    expect(p.learn(restarted, p.now()).allow_tools).toEqual([]);
  });
});

describe("allowing a tool in the composer", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    permissions.reset();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  const openB = (answer: (body: Record<string, unknown>) => Promise<Response>) => {
    const backend = new Backend(() => {});
    backend.over = true;
    const sent: Record<string, unknown>[] = [];
    vi.stubGlobal("fetch", (_url: string, init: RequestInit = {}) => {
      if (init.method !== "PATCH") return Promise.resolve(Response.json([]));
      const body = JSON.parse(init.body as string) as Record<string, unknown>;
      sent.push(body);
      return answer(body);
    });
    useChat.setState({ chat: backend.settings(), answers: {} });
    return { backend, sent };
  };

  it("is tried again if a change of another tool got there first", async () => {
    let n = 0;
    const { backend, sent } = openB((body) =>
      Promise.resolve(
        n++ ? Response.json(backend.patch(body)[1]) : Response.json({}, { status: 409 }),
      ),
    );
    await state().update({ permit_tools: [TOOL] });
    expect(sent).toHaveLength(2);
    expect(state().chat!.allow_tools).toEqual([TOOL]);
  });

  it("is not tried again once the user wants it to ask", async () => {
    let refuse = () => {};
    const { backend, sent } = openB((body) =>
      body.permit_tools
        ? new Promise((done) => (refuse = () => done(Response.json({}, { status: 409 }))))
        : Promise.resolve(Response.json(backend.patch(body)[1])),
    );
    const allowing = state().update({ permit_tools: [TOOL] });
    expect(state().maybeAllowed).toEqual([TOOL]);
    await state().update({ ask_tools: [TOOL] });
    refuse();
    await allowing;
    expect(sent).toHaveLength(2);
    expect([state().chat!.allow_tools, state().maybeAllowed]).toEqual([[], []]);
  });

  it.each([
    ["Manual", { ask_tools: [TOOL] }, [OTHER]],
    ["Auto", { permit_tools: [autoFor(TOOL)] }, [OTHER, autoFor(TOOL)]],
  ])(
    "is not tried again over a later %s, also if it was known to be late",
    async (_, later, end) => {
      let refuse = () => {};
      const { backend, sent } = openB((body) =>
        sent.length === 1
          ? new Promise((done) => (refuse = () => done(Response.json({}, { status: 409 }))))
          : Promise.resolve(Response.json(backend.patch(body)[1])),
      );
      const allowing = state().update({ permit_tools: [TOOL] });
      await state().update({ permit_tools: [OTHER] }); // so the first can't come any more
      expect(state().maybeAllowed).toEqual([]);
      await state().update(later);
      refuse();
      await allowing;
      expect(sent).toHaveLength(3);
      expect(state().chat!.allow_tools).toEqual(end);
    },
  );

  it("is tried again for the other tools, if one of them was changed since", async () => {
    let refuse = () => {};
    const { backend, sent } = openB((body) =>
      sent.length === 1
        ? new Promise((done) => (refuse = () => done(Response.json({}, { status: 409 }))))
        : Promise.resolve(Response.json(backend.patch(body)[1])),
    );
    const all = state().update({ permit_tools: [TOOL, OTHER] });
    await state().update({ permit_tools: [autoFor(TOOL)] });
    refuse();
    await all;
    expect(sent[2]).toMatchObject({ permit_tools: [OTHER] });
    expect(state().chat!.allow_tools).toEqual([autoFor(TOOL), OTHER]);
  });

  it("says so if it fails, until it is chosen again", async () => {
    let status = 507;
    const { backend } = openB((body) =>
      Promise.resolve(
        status === 200
          ? Response.json(backend.patch(body)[1])
          : Response.json({ detail: "The disk is full" }, { status }),
      ),
    );
    await state()
      .update({ permit_tools: [autoFor(TOOL)] })
      .catch(() => {});
    expect(state().permissionErr).toContain("The disk is full");
    expect([state().chat!.allow_tools, state().maybeAllowed]).toEqual([[], []]);
    status = 200;
    await state().update({ permit_tools: [autoFor(TOOL)] });
    expect(state().permissionErr).toBeNull();
  });

  it("belongs to a new chat before that is made", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(Response.json([])));
    state().newChat();
    await state().update({ permit_tools: ["a", "b", "auto:c"] });
    await state().update({ permit_tools: ["auto:b", "c"] });
    await state().update({ ask_tools: ["a"] });
    await state().update({ params: { top_k: 1 } });
    expect(state().draft.allow_tools).toEqual(["auto:b", "c"]);
    state().newChat();
    expect(state().draft.allow_tools).toBeUndefined();
  });
});

describe("permissions, in any order", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  // For a longer search: VITE_ORDERS=2000 npx vitest run permissions
  const { from, many } = orders(1000);
  it("what may run without asking can be taken back, and what asks can be answered", async () => {
    const seen = await playAll({ from, many }, play);
    // All of it came up.
    if (many >= 1000) {
      for (const s of [
        "Always",
        "Run",
        "Skip",
        "Ask again",
        "Allow",
        "Auto",
        "Allow all",
        "Auto for all",
      ]) {
        expect(seen).toContain(s);
      }
      for (const s of [
        "leave",
        "come back",
        "answer is lost",
        "PATCH b is lost",
        "the file changes",
        "16 seconds",
      ]) {
        expect(seen).toContain(s);
      }
    }
  }, 60_000);
});
