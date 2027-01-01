/// <reference types="node" />
import { setFlagsFromString } from "node:v8";
import { runInNewContext } from "node:vm";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nothing } from "@/features/composer/attach";
import { useUi } from "@/app/ui";
import type { ChatFull, ServerMessage } from "@/lib/api";
import { guardLeave } from "./actions";
import { changesFiles } from "./derive";
import { permissions } from "./permissions";
import { fromServer, useChat, siblingsOf } from "./store";
import { pathTo } from "./tree";

const sel = { endpointId: "ep1", modelId: "m1" };

type Call = { method: string; url: string; body: unknown };

function sse(events: [string, unknown][]): Response {
  const body = events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join("");
  return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
}

/** Stub fetch with handlers keyed by "METHOD /path"; records every call. */
function mockFetch(handlers: Record<string, (body: unknown) => Response | Promise<Response>>) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const method = init.method ?? "GET";
      const body = typeof init.body === "string" ? JSON.parse(init.body) : undefined;
      calls.push({ method, url, body });
      const h = handlers[`${method} ${url}`];
      if (!h) return Response.json({ detail: `no mock for ${method} ${url}` }, { status: 500 });
      return h(body);
    }),
  );
  return calls;
}

const meta = (over: Partial<ChatFull> = {}): ChatFull => ({
  id: "c1",
  title: "",
  endpoint_id: "ep1",
  model_id: "m1",
  system_prompt: null,
  params: {},
  tools: null,
  skills: null,
  allow_tools: [],
  pinned: false,
  work_dir: null,
  active_leaf_id: null,
  temporary: false,
  created_at: "2026-12-18T10:00:00Z",
  updated_at: "2026-12-18T10:00:00Z",
  messages: [],
  generating: false,
  ...over,
});

const msg = (
  id: string,
  parent_id: string | null,
  role: "user" | "assistant",
  content: string,
  t: number,
  status = "done",
): ServerMessage => ({
  id,
  parent_id,
  role,
  content,
  reasoning: null,
  model_id: role === "assistant" ? "m1" : null,
  stats: role === "assistant" ? { status: status as "done" } : null,
  created_at: `2026-12-18T10:00:0${t}Z`,
});

const state = () => useChat.getState();
const tick = () => new Promise((r) => setTimeout(r));
const path = () => pathTo(state().messages, state().leafId);

async function settled() {
  await vi.waitFor(() => expect(state().streaming).toBe(false));
}

beforeEach(() => {
  permissions.reset();
  useChat.setState({ chat: null }); // so newChat() has no temporary chat to delete
  state().newChat();
  state().takeUnsent(); // what an earlier test left on screen as not sent
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("chat store", () => {
  it("splits a reply into tool rounds and fills in the calls", async () => {
    mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () =>
        sse([
          ["user_message", msg("u1", null, "user", "cats?", 1)],
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["reasoning_delta", { text: "Search." }],
          ["content_delta", { text: "Looking." }],
          [
            "tool_call",
            {
              round: 0,
              call_id: "c1",
              name: "web_search",
              arguments: { query: "cats" },
              think_ms: 800,
            },
          ],
          [
            "tool_call",
            { round: 0, call_id: "c2", name: "fetch_page", arguments: { url: "https://a.org" } },
          ],
          ["tool_status", { call_id: "c1", status: "running" }],
          [
            "tool_result",
            { call_id: "c2", ok: false, summary: "HTTP 404", meta: {}, duration_ms: 90 },
          ],
          [
            "tool_result",
            {
              call_id: "c1",
              ok: true,
              summary: "1 results",
              meta: {
                query: "cats",
                results: [{ n: 1, title: "A", url: "https://a.org", snippet: "" }],
              },
              duration_ms: 1200,
            },
          ],
          ["content_delta", { text: "Cats [1]." }],
          ["done", { finish_reason: "stop", think_ms: null }],
        ]),
      "GET /api/chats": () => Response.json([]),
    });

    await state().send("cats?", sel);
    await settled();

    const reply = path()[1]!;
    expect(reply.content).toBe("Cats [1].");
    expect(reply.reasoning).toBe("");
    expect(reply.rounds).toHaveLength(1);
    const round = reply.rounds[0]!;
    expect(round).toMatchObject({ content: "Looking.", reasoning: "Search.", thinkMs: 800 });
    expect(round.calls.map((c) => [c.id, c.status, c.summary])).toEqual([
      ["c1", "done", "1 results"],
      ["c2", "error", "HTTP 404"],
    ]);
  });

  it("shows the skill a message picked as soon as the backend answers", async () => {
    const user = msg("u1", null, "user", "/notes go", 1);
    const content = [
      { type: "text", text: "/notes go" },
      { type: "skill", name: "notes", text: "Briefly." },
    ];
    mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () =>
        sse([
          ["user_message", { ...user, content }],
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ]),
    });
    await state().send("/notes go", { endpointId: "e1", modelId: "m1" });
    expect(path()[0]).toMatchObject({
      content: "/notes go",
      skill: { name: "notes", text: "Briefly." },
    });
  });

  it("pauses a call for approval and answers it", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const enc = new TextEncoder();
    const ev = (e: string, d: unknown) => enc.encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`);
    const calls = mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () =>
        new Response(
          new ReadableStream({
            async start(c) {
              c.enqueue(ev("user_message", msg("u1", null, "user", "calc", 1)));
              c.enqueue(ev("message_start", { message_id: "a1", parent_id: "u1", model: "m1" }));
              const call = { round: 0, call_id: "t1", name: "run_python", arguments: {} };
              c.enqueue(ev("tool_call", call));
              const args = { code: "1+1" };
              c.enqueue(
                ev("tool_status", {
                  call_id: "t1",
                  status: "needs_approval",
                  approval_id: "q1",
                  arguments: args,
                  meta: { diff: "+x" },
                }),
              );
              await gate;
              c.enqueue(ev("tool_status", { call_id: "t1", status: "running" }));
              const result = { call_id: "t1", ok: true, status: "done", summary: "Done" };
              c.enqueue(ev("tool_result", { ...result, meta: { result: "2" }, duration_ms: 5 }));
              c.enqueue(ev("content_delta", { text: "It is 2." }));
              c.enqueue(ev("done", { finish_reason: "stop" }));
              c.close();
            },
          }),
          { headers: { "Content-Type": "text/event-stream" } },
        ),
      "POST /api/chats/c1/tool-approval": () => {
        release();
        const chat = meta({ allow_tools: ["run_python"], as_of: { run: "r", n: 1 } });
        return Response.json({ ok: true, tool: "run_python", chat });
      },
      "GET /api/chats": () => Response.json([]),
    });

    const sending = state().send("calc", sel);
    await vi.waitFor(() =>
      expect(path()[1]?.rounds[0]?.calls[0]).toMatchObject({
        status: "needs_approval",
        arguments: { code: "1+1" },
        meta: { diff: "+x" },
      }),
    );
    await state().answerTool("t1", true, true);
    expect(calls.find((c) => c.url.endsWith("/tool-approval"))!.body).toEqual({
      call_id: "t1",
      message_id: "a1",
      approval_id: "q1",
      approve: true,
      always: true,
      always_id: "q1",
    });
    expect(state().chat!.allow_tools).toEqual(["run_python"]);
    await sending;
    await settled();
    const reply = path()[1]!;
    expect(reply.rounds[0]!.calls[0]).toMatchObject({ status: "done", meta: { result: "2" } });
    expect(reply.content).toBe("It is 2.");
  });

  /** A chat that is made, and whose permissions are saved, when the test says so. */
  const slowPermissions = (allow: string[]) => {
    let made = () => {};
    let saved = allow;
    const held: ((status?: number) => void)[] = [];
    let id = "";
    const chat = () => meta({ id, allow_tools: [...saved] });
    const ofChat = (newId: string): Parameters<typeof mockFetch>[0] => ({
      [`PATCH /api/chats/${(id = newId)}`]: (body) =>
        new Promise((r) => {
          const { ask_tools = [], permit_tools = [] } = body as Record<string, string[]>;
          held.push((status = 200) => {
            if (status !== 200) return r(Response.json({ detail: "No" }, { status }));
            const names = [...ask_tools, ...permit_tools].map((t) => t.replace("auto:", ""));
            saved = saved.filter((t) => !names.includes(t.replace("auto:", "")));
            saved.push(...permit_tools);
            r(Response.json(chat()));
          });
        }),
      [`POST /api/chats/${id}/messages`]: () => sse([["done", { finish_reason: "stop" }]]),
      [`POST /api/chats/${id}/regenerate`]: () => sse([["done", { finish_reason: "stop" }]]),
      [`GET /api/chats/${id}`]: () => Response.json(chat()),
    });
    const handlers: Parameters<typeof mockFetch>[0] = {
      ...ofChat("c1"),
      "POST /api/chats": (body) => {
        Object.assign(handlers, ofChat((body as { new_id: string }).new_id));
        return new Promise((r) => (made = () => r(Response.json(chat(), { status: 201 }))));
      },
      "GET /api/chats/c2": () => Response.json(meta({ id: "c2" })),
      "GET /api/chats": () => Response.json([]),
    };
    const calls = mockFetch(handlers);
    return {
      held,
      id: () => id,
      make: () => made(),
      saved: () => saved,
      patches: () => calls.filter((c) => c.method === "PATCH").map((c) => c.body),
      asked: (what: string) => calls.some((c) => c.method === "POST" && c.url.endsWith(what)),
    };
  };

  it.each([200, 500])(
    "the first message waits for a permission changed while its chat was made (%i)",
    async (status) => {
      const b = slowPermissions(["run_python", "x"]);
      await state().update({ permit_tools: ["run_python", "x"] });
      const sending = state().send("go", sel);
      await vi.waitFor(() => expect(b.asked("/chats")).toBe(true));
      await state().update({ permit_tools: ["auto:run_python"] });
      await state().update({ ask_tools: ["x"] });
      b.make();
      await vi.waitFor(() => expect(b.held).toHaveLength(2));
      expect(b.patches()).toMatchObject([
        { ask_tools: ["x"] },
        { permit_tools: ["auto:run_python"] },
      ]);
      expect(useUi.getState().chatId).toBe(b.id()); // it doesn't wait with that
      expect(state().maybeAllowed).toEqual(["auto:run_python"]);
      b.held[1]!();
      await new Promise((r) => setTimeout(r, 10));
      expect(b.asked("/messages")).toBe(false);
      b.held[0]!(status);
      await sending;
      expect(b.asked("/messages")).toBe(status === 200);
      expect(!!state().permissionErr).toBe(status === 500);
      expect(state().takeUnsent()?.text).toBe(status === 500 ? "go" : undefined);
    },
  );

  it("a permission changed while its chat was made counts also if that chat is left", async () => {
    const b = slowPermissions(["run_python", "x"]);
    await state().update({ permit_tools: ["run_python", "x"] });
    const sending = state().send("go", sel);
    await vi.waitFor(() => expect(b.asked("/chats")).toBe(true));
    await state().update({ ask_tools: ["run_python"] });
    await state().open("c2");
    b.make();
    await vi.waitFor(() => expect(b.held).toHaveLength(1));
    expect(b.patches()).toMatchObject([{ ask_tools: ["run_python"] }]);
    await new Promise((r) => setTimeout(r, 10));
    expect(b.asked("/messages")).toBe(false);
    b.held[0]!();
    await vi.waitFor(() => expect(b.asked("/messages")).toBe(true));
    await sending;
    expect(b.saved()).toEqual(["x"]);
    expect(state().chat!.id).toBe("c2");
  });

  it("what is chosen in such a chat itself counts over what was chosen before", async () => {
    const b = slowPermissions(["run_python", "x"]);
    await state().update({ permit_tools: ["run_python", "x"] });
    const sending = state().send("go", sel);
    await vi.waitFor(() => expect(b.asked("/chats")).toBe(true));
    await state().update({ permit_tools: ["auto:run_python", "auto:x"] });
    await state().open("c2");
    await state().open(b.id()); // found in the list before the answer to making it is there
    const later = state().update({ ask_tools: ["x"] });
    b.held[0]!();
    await later;
    b.make();
    await new Promise((r) => setTimeout(r, 10));
    expect(b.patches().slice(1)).toMatchObject([{ permit_tools: ["auto:run_python"] }]);
    b.held[1]!();
    await sending;
    expect(b.saved()).toEqual(["auto:run_python"]);
  });

  it("a reply that is written again waits for a changed permission", async () => {
    const b = slowPermissions(["x"]);
    const messages = [msg("u1", null, "user", "go", 1), msg("a1", "u1", "assistant", "Hi", 2)];
    useChat.setState({
      chat: meta({ allow_tools: ["x"] }),
      messages: Object.fromEntries(messages.map((m) => [m.id, fromServer(m)!])),
      leafId: "a1",
    });
    const change = state().update({ ask_tools: ["x"] });
    const again = state().regenerate("a1", sel);
    await new Promise((r) => setTimeout(r, 10));
    expect(b.asked("/regenerate")).toBe(false);
    b.held[0]!();
    await change;
    await again;
    expect(b.asked("/regenerate")).toBe(true);
  });

  it("marks skipped calls, and calls still waiting when the reply ends", async () => {
    mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () =>
        sse([
          ["user_message", msg("u1", null, "user", "go", 1)],
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["tool_call", { round: 0, call_id: "t1", name: "x__a", arguments: {} }],
          ["tool_call", { round: 0, call_id: "t2", name: "x__b", arguments: {} }],
          ["tool_status", { call_id: "t1", status: "needs_approval" }],
          ["tool_status", { call_id: "t2", status: "needs_approval" }],
          [
            "tool_result",
            { call_id: "t1", ok: false, status: "skipped", summary: "Skipped", meta: {} },
          ],
          ["done", { finish_reason: "cancelled" }],
        ]),
      "GET /api/chats": () => Response.json([]),
    });
    await state().send("go", sel);
    await settled();
    expect(path()[1]!.rounds[0]!.calls.map((c) => c.status)).toEqual(["skipped", "cancelled"]);
  });

  it("reads saved tool rounds", async () => {
    const reply = {
      ...msg("a1", "u1", "assistant", "Done.", 2),
      tool_calls: [
        {
          content: "",
          reasoning: "r",
          think_ms: 300,
          calls: [
            {
              id: "c1",
              name: "web_search",
              arguments: { query: "x" },
              status: "cancelled" as const,
            },
          ],
        },
      ],
    };
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(
          meta({ active_leaf_id: "a1", messages: [msg("u1", null, "user", "x", 1), reply] }),
        ),
    });
    await state().open("c1");
    expect(path()[1]!.rounds[0]).toMatchObject({ reasoning: "r", thinkMs: 300 });
    expect(path()[1]!.rounds[0]!.calls[0]!.status).toBe("cancelled");
  });

  it("undoes a reply's file changes and marks the replies undone", async () => {
    const edited = (id: string, parent: string, t: number) => ({
      ...msg(id, parent, "assistant", "Done.", t),
      tool_calls: [
        {
          content: "",
          reasoning: null,
          think_ms: null,
          calls: [{ id: `c${t}`, name: "edit_file", arguments: {}, status: "done" as const }],
        },
      ],
    });
    const calls = mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(
          meta({
            work_dir: "/w",
            active_leaf_id: "a2",
            messages: [
              msg("u1", null, "user", "x", 1),
              edited("a1", "u1", 2),
              msg("u2", "a1", "user", "y", 3),
              edited("a2", "u2", 4),
            ],
          }),
        ),
      "POST /api/chats/c1/messages/a1/undo": () =>
        Response.json({ undone: ["a1", "a2"], replies: [], files: [] }),
    });
    await state().open("c1");
    expect(changesFiles(path()[1]!)).toBe(true);
    expect(changesFiles(path()[0]!)).toBe(false);
    await state().undo("a1", "t0ken", true);
    expect(calls.at(-1)!.body).toEqual({ token: "t0ken", keep: true });
    expect([path()[1]!.undone, path()[3]!.undone]).toEqual([true, true]);
  });

  it("reads a reply undone earlier", async () => {
    const reply = msg("a1", "u1", "assistant", "Done.", 2);
    reply.stats = { status: "done", undone: { at: "t", files: ["a.txt"] } };
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(
          meta({ active_leaf_id: "a1", messages: [msg("u1", null, "user", "x", 1), reply] }),
        ),
    });
    await state().open("c1");
    expect(path()[1]!.undone).toBe(true);
  });

  it("creates the chat with its first message and streams the reply", async () => {
    const calls = mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () =>
        sse([
          ["user_message", msg("u1", null, "user", "hi", 1)],
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["reasoning_delta", { text: "Hmm. " }],
          ["reasoning_delta", { text: "Ok." }],
          ["content_delta", { text: "Hello" }],
          ["content_delta", { text: " there" }],
          ["usage", { prompt_tokens: 5, completion_tokens: 3, tok_per_s: 42 }],
          ["done", { finish_reason: "stop", duration_ms: 84_000 }],
          ["title", { chat_id: "c1", title: "Greetings" }],
        ]),
      "GET /api/chats": () => Response.json([]),
    });

    await state().send("  hi  ", sel);
    await settled();

    expect(Object.keys(state().messages).sort()).toEqual(["a1", "u1"]);
    const [user, reply] = path();
    expect(user).toMatchObject({ id: "u1", role: "user", content: "hi", parentId: null });
    expect(reply).toMatchObject({
      id: "a1",
      parentId: "u1",
      reasoning: "Hmm. Ok.",
      content: "Hello there",
      status: "done",
      usage: { tok_per_s: 42 },
      durationMs: 84_000,
    });
    expect(reply!.thinkMs).toBeTypeOf("number");
    expect(state().chat?.title).toBe("Greetings");

    expect(calls[0]).toMatchObject({
      method: "POST",
      url: "/api/chats",
      body: { temporary: false, endpoint_id: "ep1", model_id: "m1" },
    });
    expect(calls[1]!.body).toEqual({
      content: "hi",
      endpoint_id: "ep1",
      model: "m1",
      new_id: expect.stringMatching(/^[0-9a-f]{32}$/),
    });
  });

  it("continues from the active leaf", async () => {
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(
          meta({
            active_leaf_id: "a1",
            messages: [msg("u1", null, "user", "one", 1), msg("a1", "u1", "assistant", "A", 2)],
          }),
        ),
    });
    await state().open("c1");
    const calls = mockFetch({
      "POST /api/chats/c1/messages": () =>
        sse([
          ["user_message", msg("u2", "a1", "user", "two", 3)],
          ["message_start", { message_id: "a2", parent_id: "u2", model: "m1" }],
          ["content_delta", { text: "B" }],
          ["done", { finish_reason: "stop" }],
        ]),
      "GET /api/chats": () => Response.json([]),
    });
    await state().send("two", sel);
    await settled();
    expect(calls[0]!.body).toMatchObject({ parent_id: "a1" });
    expect(path().map((m) => m.content)).toEqual(["one", "A", "two", "B"]);
  });

  it("regenerates as a sibling and switches between versions", async () => {
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(
          meta({
            active_leaf_id: "a1",
            messages: [msg("u1", null, "user", "q", 1), msg("a1", "u1", "assistant", "first", 2)],
          }),
        ),
    });
    await state().open("c1");
    const calls = mockFetch({
      "POST /api/chats/c1/regenerate": () =>
        sse([
          [
            "message_start",
            { message_id: "a2", parent_id: "u1", model: "m1", created_at: "2026-12-18T10:00:05Z" },
          ],
          ["content_delta", { text: "second" }],
          ["done", { finish_reason: "stop" }],
        ]),
      "PATCH /api/chats/c1": () => Response.json(meta()),
      "GET /api/chats": () => Response.json([]),
    });
    await state().regenerate("a1", sel);
    await settled();
    expect(calls[0]!.body).toEqual({
      message_id: "a1",
      endpoint_id: "ep1",
      model: "m1",
      new_id: expect.any(String),
    });
    expect(path().map((m) => m.content)).toEqual(["q", "second"]);
    expect(siblingsOf(state().messages, "a2")).toMatchObject({ index: 1 });

    state().switchBranch("a2", -1);
    expect(path().map((m) => m.content)).toEqual(["q", "first"]);
    expect(calls.at(-1)).toMatchObject({
      method: "PATCH",
      url: "/api/chats/c1",
      body: { active_leaf_id: "a1" },
    });
  });

  it("edits a message by sending a sibling with the same parent", async () => {
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(
          meta({
            active_leaf_id: "a1",
            messages: [msg("u1", null, "user", "old", 1), msg("a1", "u1", "assistant", "A", 2)],
          }),
        ),
    });
    await state().open("c1");
    const calls = mockFetch({
      "POST /api/chats/c1/messages": () =>
        sse([
          ["user_message", msg("u2", null, "user", "new", 3)],
          ["message_start", { message_id: "a2", parent_id: "u2", model: "m1" }],
          ["content_delta", { text: "B" }],
          ["done", { finish_reason: "stop" }],
        ]),
      "GET /api/chats": () => Response.json([]),
    });
    await state().edit("u1", "new", sel);
    await settled();
    expect(calls[0]!.body).toMatchObject({ content: "new", parent_id: null });
    expect(path().map((m) => m.content)).toEqual(["new", "B"]);
    expect(siblingsOf(state().messages, "u2")).toMatchObject({ index: 1 });
    expect(siblingsOf(state().messages, "u2").list).toHaveLength(2);
  });

  it("marks errors, and replies cut off without done", async () => {
    mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () =>
        sse([
          ["user_message", msg("u1", null, "user", "x", 1)],
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["error", { message: "HTTP 500: boom" }],
        ]),
      "GET /api/chats": () => Response.json([]),
    });
    await state().send("x", sel);
    await settled();
    expect(path().at(-1)).toMatchObject({ status: "error", error: "HTTP 500: boom" });

    mockFetch({
      "POST /api/chats/c1/regenerate": () =>
        sse([
          ["message_start", { message_id: "a2", parent_id: "u1", model: "m1" }],
          ["content_delta", { text: "par" }],
        ]),
      "GET /api/chats": () => Response.json([]),
    });
    await state().regenerate("a1", sel);
    // It tries to find out more first.
    await vi.waitFor(() => expect(state().streaming).toBe(false), 4000);
    expect(path().at(-1)).toMatchObject({
      id: "a2",
      status: "error",
      content: "par",
      unsure: true,
    });
  });

  it("reports a failure to create the chat", async () => {
    mockFetch({
      "POST /api/chats": () => Response.json({ detail: "Endpoint not found" }, { status: 404 }),
    });
    await state().send("x", sel);
    expect(state().streaming).toBe(false);
    expect(path().at(-1)).toMatchObject({ status: "error", error: "Endpoint not found" });
  });

  it.each(["chat", "a.txt", "b.txt"])("stop() while sending (%s) sends nothing", async (at) => {
    let release: (() => void) | undefined;
    const hold = <T>(name: string, value: () => T) =>
      name === at ? new Promise<T>((r) => (release = () => r(value()))) : value();
    const calls = mockFetch({
      "POST /api/chats": () => hold("chat", () => Response.json(meta(), { status: 201 })),
      "POST /api/chats/c1/attachments": (body) => {
        const { name } = body as { name: string };
        return hold(name, () => Response.json({ type: "attachment", id: name, name }));
      },
      "POST /api/chats/c1/messages": () => sse([["done", { finish_reason: "stop" }]]),
      "GET /api/chats": () => Response.json([]),
    });
    const file = (name: string) => ({ key: name, name, mime: "text/plain", size: 1, data: "eA==" });
    const files = [file("a.txt"), file("b.txt")] as Parameters<ReturnType<typeof state>["send"]>[2];
    const sent = state().send("x", sel, files);
    await vi.waitFor(() => expect(release).toBeDefined());
    state().stop();
    expect(state()).toMatchObject({ streaming: true, stopping: true });
    release!();
    await sent;
    await settled();
    expect(calls.some((c) => /\/(messages|stop)$/.test(c.url))).toBe(false);
    expect(state()).toMatchObject({
      streaming: false,
      stopping: false,
      messages: {},
      leafId: null,
    });
    // The message goes back to the box, once.
    expect(state().takeUnsent()).toEqual({ text: "x", files });
    expect(state().takeUnsent()).toBeNull();
    await state().send("again", sel);
    expect(calls.filter((c) => c.url.endsWith("/messages"))).toHaveLength(1);
  });

  describe("a message whose chat is left while it's sent", () => {
    const file = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
    const files = [file] as Parameters<ReturnType<typeof state>["send"]>[2];

    /** Chat c1 whose creation and upload wait for `release`; chat b, with a reply that goes on. */
    function setUp(upload: () => Response) {
      const held: Record<string, () => void> = {};
      const hold = (name: string, value: () => Response) =>
        new Promise<Response>((r) => (held[name] = () => r(value())));
      let signal: AbortSignal | undefined;
      const calls = mockFetch({
        "POST /api/chats": () => hold("chat", () => Response.json(meta(), { status: 201 })),
        "POST /api/chats/c1/attachments": () => hold("upload", upload),
        "POST /api/chats/c1/messages": () =>
          sse([
            ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
            ["done", { finish_reason: "stop" }],
          ]),
        "GET /api/chats/c1": () => Response.json(meta()),
        "GET /api/chats/b": () => Response.json(meta({ id: "b" })),
        "POST /api/chats/b/messages": () =>
          new Response(
            new ReadableStream({
              start(c) {
                c.enqueue(
                  new TextEncoder().encode(
                    'event: message_start\ndata: {"message_id":"b1","parent_id":"u","model":"m1"}\n\n',
                  ),
                );
              },
            }),
          ),
        "GET /api/chats": () => Response.json([]),
      });
      const plain = globalThis.fetch;
      vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
        if (url === "/api/chats/b/messages") signal = init?.signal ?? undefined;
        return plain(url, init);
      });
      return { calls, held, signalOfB: () => signal };
    }

    it("is sent without touching the chat that is open now", async () => {
      const { calls, held, signalOfB } = setUp(() =>
        Response.json({ type: "attachment", id: "f1", name: "a.txt" }),
      );
      const sent = state().send("x", sel, files);
      await vi.waitFor(() => expect(held.chat).toBeDefined());
      held.chat!();
      await vi.waitFor(() => expect(held.upload).toBeDefined());
      await state().open("b");
      void state().send("in b", sel);
      await vi.waitFor(() => expect(state().messages["b1"]).toBeDefined());
      const before = state();
      held.upload!();
      await sent;
      expect(calls.filter((c) => c.url === "/api/chats/c1/messages")).toHaveLength(1);
      expect(signalOfB()!.aborted).toBe(false);
      expect(state()).toMatchObject({ streaming: true, leafId: "b1", unsent: null });
      expect(state().messages).toBe(before.messages);
      expect(state().chat!.id).toBe("b");
    });

    it("doesn't bring its new chat back", async () => {
      const { calls, held } = setUp(() => Response.json({}));
      const sent = state().send("x", sel);
      await vi.waitFor(() => expect(held.chat).toBeDefined());
      state().stop();
      await state().open("b");
      held.chat!();
      await sent;
      await settled();
      expect(state().chat!.id).toBe("b");
      expect(state()).toMatchObject({ streaming: false, messages: {}, unsent: null });
      expect(calls.some((c) => c.url === "/api/chats/c1/messages")).toBe(false);
      // The stopped text waits where it was written.
      state().newChat();
      expect(state().takeUnsent()).toMatchObject({ text: "x" });
    });

    it("comes back to its message box if it fails", async () => {
      const { held } = setUp(() => Response.json({ detail: "Too big" }, { status: 413 }));
      const sent = state().send("x", sel, files);
      await vi.waitFor(() => expect(held.chat).toBeDefined());
      held.chat!();
      await vi.waitFor(() => expect(held.upload).toBeDefined());
      await state().open("b");
      held.upload!();
      await sent;
      expect(state()).toMatchObject({ messages: {}, unsent: null, streaming: false });
      await state().open("c1");
      expect(state().takeUnsent()).toEqual({ text: "x", files });
    });

    it.each([
      [0, 1],
      [1, 0],
    ])("comes back whole if two fail, whichever is first (%i, %i)", async (...order) => {
      const fail: (() => void)[] = [];
      mockFetch({
        "GET /api/chats/b": () => Response.json(meta({ id: "b" })),
        "GET /api/chats": () => Response.json([]),
        "POST /api/chats": () =>
          new Promise<Response>((r) =>
            fail.push(() => r(Response.json({ detail: "No" }, { status: 500 }))),
          ),
      });
      const second = [{ ...files![0]!, key: "k2" }];
      // Each in a new chat, which can't be made.
      const sent = [state().send("one", sel, files)];
      await state().open("b");
      state().newChat();
      sent.push(state().send("two", sel, second));
      await vi.waitFor(() => expect(fail).toHaveLength(2));
      await state().open("b");
      for (const n of order) {
        fail[n]!();
        await sent[n]!;
      }
      expect(state().unsent).toBeNull();
      state().newChat();
      // They stay until the message box takes them.
      await state().open("b");
      state().newChat();
      expect(state().takeUnsent()).toEqual({ text: "one\n\ntwo", files: [...files!, ...second] });
      expect(state().takeUnsent()).toBeNull();
      await state().open("b");
      state().newChat();
      expect(state().unsent).toBeNull();
    });

    it.each(["fails", "is sent"])("holds the next one back while it is sent (%s)", async (how) => {
      const saved: ServerMessage[] = [];
      let upload!: () => void;
      const posts: { content: string; parent_id: string | null }[] = [];
      mockFetch({
        "GET /api/chats/c1": () =>
          Response.json(meta({ messages: saved, active_leaf_id: saved.at(-1)?.id ?? null })),
        "GET /api/chats/b": () => Response.json(meta({ id: "b" })),
        "GET /api/chats": () => Response.json([]),
        "POST /api/chats/c1/attachments": () =>
          new Promise<Response>(
            (r) =>
              (upload = () =>
                r(
                  how === "fails"
                    ? Response.json({ detail: "No" }, { status: 500 })
                    : Response.json({ type: "attachment", id: "f1", name: "a.txt" }),
                )),
          ),
        "POST /api/chats/c1/messages": (body) => {
          const { content, parent_id, new_id } = body as Record<string, string>;
          posts.push({ content: content!, parent_id: parent_id ?? null });
          const user = msg(new_id!, parent_id ?? null, "user", content!, posts.length * 2);
          const id = `r${posts.length}`;
          saved.push(user, msg(id, user.id, "assistant", "ok", posts.length * 2 + 1));
          return sse([
            ["user_message", user],
            ["message_start", { message_id: id, parent_id: user.id, model: "m1" }],
            ["done", { finish_reason: "stop" }],
          ]);
        },
      });
      await state().open("c1");
      const one = state().send("one", sel, files);
      await vi.waitFor(() => expect(upload).toBeDefined());
      await state().open("b");
      await state().open("c1");
      await state().send("two", sel);
      expect(state()).toMatchObject({ held: true, streaming: false, messages: {} });
      expect(state().takeUnsent()).toEqual({ text: "two", files: [] });
      expect(posts).toEqual([]);
      upload();
      await one;
      if (how === "fails") {
        expect(state().takeUnsent()).toEqual({ text: "one", files });
      } else {
        await vi.waitFor(() => expect(state().leafId).toBe("r1"));
      }
      expect(state().held).toBe(false);
      await state().send("two", sel);
      await settled();
      expect(posts.at(-1)).toEqual({ content: "two", parent_id: how === "fails" ? null : "r1" });
      expect(posts).toHaveLength(how === "fails" ? 1 : 2);
    });

    it("shows the chat that was opened last, whichever is there first", async () => {
      let late!: () => void;
      mockFetch({
        "GET /api/chats/a": () =>
          new Promise<Response>((r) => (late = () => r(Response.json(meta({ id: "a" }))))),
        "GET /api/chats/b": () => Response.json(meta({ id: "b" })),
        "GET /api/chats": () => Response.json([]),
      });
      const first = state().open("a");
      await state().open("b");
      late();
      await first;
      expect(state().chat!.id).toBe("b");
    });
  });

  it.each(["another chat", "a newer reply"])("a late failure to stop spares %s", async (next) => {
    let fail!: () => void;
    const open: { signal: AbortSignal; end: () => void }[] = [];
    mockFetch({
      "GET /api/chats/c1": () => Response.json(meta()),
      "GET /api/chats/b": () => Response.json(meta({ id: "b" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/stop": () =>
        new Promise<Response>((r) => (fail = () => r(Response.json({}, { status: 500 })))),
    });
    const plain = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      if (!url.endsWith("/messages")) return plain(url, init);
      const id = `r${open.length}`;
      const body = new ReadableStream({
        start(c) {
          const say = (event: string, data: object) =>
            c.enqueue(
              new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
            );
          say("message_start", { message_id: id, parent_id: "u", model: "m1" });
          open.push({
            signal: init!.signal!,
            end: () => {
              say("done", { finish_reason: "cancelled" });
              c.close();
            },
          });
        },
      });
      return Promise.resolve(new Response(body));
    });
    await state().open("c1");
    void state().send("a", sel);
    await vi.waitFor(() => expect(state().messages["r0"]).toBeDefined());
    state().stop();
    if (next === "another chat") await state().open("b");
    else {
      open[0]!.end();
      await settled();
    }
    void state().send("b", sel);
    await vi.waitFor(() => expect(state().messages["r1"]).toBeDefined());
    fail();
    await new Promise((r) => setTimeout(r, 20));
    expect(open[1]!.signal.aborted).toBe(false);
    expect(state().streaming).toBe(true);
  });

  /** Chat c1, whose replies r0, r1… end when told to. `stop` answers requests to stop. */
  function followed(stop: (body: unknown) => Response | Promise<Response>, first = true) {
    const replies: { say: (event: string, data: object) => void; end: () => void }[] = [];
    const calls = mockFetch({
      "GET /api/chats/c1": () => Response.json(meta()),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/stop": stop,
      "POST /api/chats/c1/messages": () => {
        const id = `r${replies.length}`;
        return new Response(
          new ReadableStream({
            start(c) {
              const say = (event: string, data: object) =>
                c.enqueue(
                  new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
                );
              if (first) say("message_start", { message_id: id, parent_id: "u", model: "m1" });
              replies.push({ say, end: () => c.close() });
            },
          }),
        );
      },
    });
    const stops = () => calls.filter((c) => c.url.endsWith("/stop")).map((c) => c.body);
    return { replies, stops };
  }

  it("goes on following a reply that it couldn't stop", async () => {
    let answers = 0;
    const { replies, stops } = followed(() => Response.json({}, { status: answers++ ? 200 : 503 }));
    await state().open("c1");
    void state().send("a", sel);
    await vi.waitFor(() => expect(state().messages["r0"]).toBeDefined());
    state().stop();
    await vi.waitFor(() => expect(state().stopFailed).toBe(true));
    expect(state()).toMatchObject({ streaming: true, stopping: false });
    replies[0]!.say("content_delta", { text: "still here" });
    await vi.waitFor(() => expect(state().messages["r0"]!.content).toBe("still here"));
    expect(state().messages["r0"]!.status).toBe("streaming");
    state().stop(); // again
    expect(state()).toMatchObject({ stopping: true, stopFailed: false });
    await vi.waitFor(() => expect(stops()).toEqual([{ message_id: "r0" }, { message_id: "r0" }]));
    replies[0]!.say("done", { finish_reason: "cancelled" });
    replies[0]!.end();
    await settled();
    expect(state().messages["r0"]!.status).toBe("stopped");
  });

  it("believes the stream if only the answer to stop() was lost", async () => {
    const { replies } = followed(() => {
      replies[0]!.say("stopping", {});
      return Promise.reject(new TypeError("Failed to fetch"));
    });
    await state().open("c1");
    void state().send("a", sel);
    await vi.waitFor(() => expect(state().messages["r0"]).toBeDefined());
    state().stop();
    await vi.waitFor(() => expect(replies).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 20));
    replies[0]!.say("done", { finish_reason: "cancelled" });
    replies[0]!.end();
    await settled();
    expect(state()).toMatchObject({ stopping: false, stopFailed: false });
    expect(state().messages["r0"]!.status).toBe("stopped");
  });

  it("stops a reply before anything is heard of it", async () => {
    const { replies, stops } = followed(
      () => Response.json({ stopped: false, stopping: true }),
      false,
    );
    await state().open("c1");
    void state().send("a", sel);
    await vi.waitFor(() => expect(replies).toHaveLength(1));
    const id = path()[0]!.id.slice(4).replaceAll("-", "");
    state().stop();
    expect(state().stopping).toBe(true);
    await vi.waitFor(() => expect(stops()).toEqual([{ message_id: id }]));
    replies[0]!.say("message_start", { message_id: "r0", parent_id: "u", model: "m1" });
    await vi.waitFor(() => expect(state().messages["r0"]).toBeDefined());
    expect(state().stopping).toBe(true);
    replies[0]!.say("done", { finish_reason: "cancelled" });
    replies[0]!.end();
    await settled();
    expect(stops()).toHaveLength(1); // once is enough
    expect(state().messages["r0"]!.status).toBe("stopped");
  });

  it.each(["refused", "stopped", "stopping"] as const)(
    "ends a stop whose request or stream is held up (%s)",
    async (how) => {
      const saved: ServerMessage[] = [];
      let refuse!: () => void;
      let asked = 0;
      const calls = mockFetch({
        "GET /api/chats/c1": () =>
          Response.json(meta({ messages: saved, active_leaf_id: saved.at(-1)?.id ?? null })),
        "GET /api/chats": () => Response.json([]),
        "POST /api/chats/c1/withdraw": () =>
          Response.json({ state: how === "refused" ? "withdrawn" : "here" }),
        "POST /api/chats/c1/stop": () => {
          asked += 1;
          const stopping = how === "stopping" && asked === 1;
          return Response.json({ stopped: how !== "refused" && !stopping, stopping });
        },
      });
      const plain = globalThis.fetch;
      vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
        if (!url.endsWith("/messages")) return plain(url, init);
        const { new_id } = JSON.parse(init!.body as string) as { new_id: string };
        if (how !== "refused") {
          saved.push(msg(new_id, null, "user", "a", 1));
          saved.push(msg("r0", new_id, "assistant", "par", 2, "stopped"));
        }
        return new Promise<Response>((yes, no) => {
          refuse = () => yes(Response.json({ detail: "Stopped" }, { status: 409 }));
          init!.signal!.addEventListener("abort", () => no(new DOMException("", "AbortError")));
        });
      });
      await state().open("c1");
      void state().send("a", sel);
      await vi.waitFor(() => expect(refuse).toBeDefined());
      state().stop();
      await vi.waitFor(() => expect(calls.some((c) => c.url.endsWith("/stop"))).toBe(true));
      if (how === "refused") {
        await new Promise((r) => setTimeout(r, 20));
        expect(state()).toMatchObject({ streaming: true, stopping: true });
        refuse();
        await vi.waitFor(() => expect(state().takeUnsent()?.text).toBe("a"));
        expect(state().messages).toEqual({});
      } else {
        await vi.waitFor(() => expect(state().streaming).toBe(false), 10_000);
        expect(state().messages["r0"]).toMatchObject({ status: "stopped", content: "par" });
        expect(asked).toBe(how === "stopping" ? 2 : 1);
      }
      expect(state().stopping).toBe(false);
    },
    12_000,
  );

  it.each(["never answers", "then fails"])(
    "says so if a stop can't be confirmed, and can try again (%s)",
    async (how) => {
      let asked = 0;
      let works = false;
      const { replies, stops } = followed(() => {
        asked += 1;
        if (works) return Response.json({ stopped: true, stopping: false });
        if (how === "never answers") return new Promise<Response>(() => {});
        if (asked > 1) throw new TypeError("Failed to fetch");
        return Response.json({ stopped: false, stopping: true });
      });
      await state().open("c1");
      void state().send("a", sel);
      await vi.waitFor(() => expect(state().messages["r0"]).toBeDefined());
      vi.useFakeTimers();
      try {
        state().stop();
        await vi.advanceTimersByTimeAsync(10_000);
        expect(state()).toMatchObject({ stopping: true, stopFailed: false });
        await vi.advanceTimersByTimeAsync(20_000);
        expect(state()).toMatchObject({ streaming: true, stopping: false, stopFailed: true });
        const n = asked;
        expect(n).toBe(how === "never answers" ? 1 : 4);
        await vi.advanceTimersByTimeAsync(120_000);
        expect(asked).toBe(n);
        works = true;
        state().stop();
        await vi.advanceTimersByTimeAsync(100);
        expect(state()).toMatchObject({ stopping: true, stopFailed: false });
        expect(stops().at(-1)).toEqual({ message_id: "r0" });
      } finally {
        vi.useRealTimers();
      }
      // It was followed all along.
      replies[0]!.say("done", { finish_reason: "cancelled" });
      replies[0]!.end();
      await settled();
      expect(state().messages["r0"]!.status).toBe("stopped");
    },
  );

  it("keeps waiting while the backend says that it is still stopping", async () => {
    const { replies, stops } = followed(() => Response.json({ stopped: false, stopping: true }));
    await state().open("c1");
    void state().send("a", sel);
    await vi.waitFor(() => expect(state().messages["r0"]).toBeDefined());
    vi.useFakeTimers();
    try {
      state().stop();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(state()).toMatchObject({ streaming: true, stopping: true, stopFailed: false });
      expect(stops().length).toBeGreaterThan(5);
    } finally {
      vi.useRealTimers();
    }
    replies[0]!.say("done", { finish_reason: "cancelled" });
    replies[0]!.end();
    await settled();
  });

  it.each([true, false])(
    "gives the draft back if a held-up message was stopped (withdrawn: %s)",
    async (withdrawn) => {
      const file = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
      const files = [file] as Parameters<ReturnType<typeof state>["send"]>[2];
      let saved: ServerMessage[] = [];
      mockFetch({
        "GET /api/chats/c1": () =>
          Response.json(meta({ messages: saved, active_leaf_id: saved.at(-1)?.id ?? null })),
        "GET /api/chats": () => Response.json([]),
        "POST /api/chats/c1/attachments": () =>
          Response.json({ type: "attachment", id: "f1", name: "a.txt" }),
        "POST /api/chats/c1/withdraw": () =>
          Response.json({ state: withdrawn ? "withdrawn" : "here" }),
        "POST /api/chats/c1/stop": () => Response.json({ stopped: false, stopping: false }),
      });
      const plain = globalThis.fetch;
      let posted = false;
      vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
        if (!url.endsWith("/messages")) return plain(url, init);
        posted = true;
        const { new_id } = JSON.parse(init!.body as string) as { new_id: string };
        if (!withdrawn) {
          saved = [
            msg(new_id, null, "user", "a", 1),
            msg("r0", new_id, "assistant", "", 2, "stopped"),
          ];
        }
        return new Promise<Response>((_, no) =>
          init!.signal!.addEventListener("abort", () => no(new DOMException("", "AbortError"))),
        );
      });
      await state().open("c1");
      void state().send("a", sel, files);
      await vi.waitFor(() => expect(posted).toBe(true));
      state().stop();
      await vi.waitFor(() => expect(state().streaming).toBe(false), 6000);
      expect(state().stopping).toBe(false);
      if (withdrawn) {
        expect(state().takeUnsent()).toEqual({ text: "a", files });
        expect(state().takeUnsent()).toBeNull();
        expect(state()).toMatchObject({ messages: {}, leafId: null });
      } else {
        expect(state().unsent).toBeNull();
        expect(path().map((m) => m.status)).toEqual(["done", "stopped"]);
      }
    },
    8000,
  );

  it.each([true, false])(
    "gives a stopped draft back once it is known (withdrawn: %s)",
    async (withdrawn) => {
      const file = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
      const files = [file] as Parameters<ReturnType<typeof state>["send"]>[2];
      let saved: ServerMessage[] = [];
      let down = true;
      mockFetch({
        "GET /api/chats/c1": () =>
          Response.json(meta({ messages: saved, active_leaf_id: saved.at(-1)?.id ?? null })),
        "GET /api/chats": () => Response.json([]),
        "POST /api/chats/c1/attachments": () =>
          Response.json({ type: "attachment", id: "f1", name: "a.txt" }),
        "POST /api/chats/c1/withdraw": () => {
          if (down) throw new TypeError("Failed to fetch");
          return Response.json({ state: withdrawn ? "withdrawn" : "here" });
        },
        "POST /api/chats/c1/stop": () => Response.json({ stopped: false, stopping: false }),
      });
      const plain = globalThis.fetch;
      let posted = false;
      vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
        if (!url.endsWith("/messages")) return plain(url, init);
        posted = true;
        const { new_id } = JSON.parse(init!.body as string) as { new_id: string };
        if (!withdrawn) {
          saved = [
            msg(new_id, null, "user", "a", 1),
            msg("r0", new_id, "assistant", "", 2, "stopped"),
          ];
        }
        return new Promise<Response>((_, no) =>
          init!.signal!.addEventListener("abort", () => no(new DOMException("", "AbortError"))),
        );
      });
      await state().open("c1");
      void state().send("a", sel, files);
      await vi.waitFor(() => expect(posted).toBe(true));
      state().stop();
      await vi.waitFor(() => expect(state().streaming).toBe(false), 7000);
      expect(path().at(-1)).toMatchObject({ status: "error", unsure: true });
      expect(state().unsent).toBeNull();
      down = false;
      // What is written before that is known comes after it.
      if (withdrawn) void state().send("b", sel);
      else state().reconnect();
      await vi.waitFor(() => expect(state().streaming).toBe(false));
      if (withdrawn) {
        expect(state().takeUnsent()).toEqual({ text: "a\n\nb", files });
        expect(state().takeUnsent()).toBeNull();
        expect(state()).toMatchObject({ messages: {}, leafId: null, stopping: false });
      } else {
        expect(state().unsent).toBeNull();
        expect(path().map((m) => m.status)).toEqual(["done", "stopped"]);
      }
    },
    10_000,
  );

  /** Chats a and b, whose settings are saved in `saved`, with changes that wait for an answer. */
  const settingsOf = (allow: string[]) => {
    const saved: Record<string, string[]> = { a: [...allow], b: [...allow] };
    const asking: { id: string; always_id: string }[] = [];
    let moments = 0;
    const held: { take: () => void; end: (how?: "lost" | "refused") => void }[] = [];
    const chat = (id: string) => {
      const as_of = { run: "r", n: ++moments };
      return meta({ id, allow_tools: [...saved[id]!], as_of, asking: [...asking] });
    };
    const patch = (id: string) => (body: unknown) => {
      const { ask_tools = [] } = body as { ask_tools?: string[] };
      let answer: ChatFull;
      return new Promise<Response>((yes, no) => {
        const take = () => {
          saved[id] = saved[id]!.filter((t) => !ask_tools.includes(t));
          answer = chat(id);
        };
        const end = (how?: string) => {
          if (how === "lost") return no(new TypeError("Failed to fetch"));
          yes(how ? Response.json({ detail: "No" }, { status: 500 }) : Response.json(answer));
        };
        held.push({ take, end });
      });
    };
    let down = false;
    const get = (id: string) => () => {
      if (down) throw new TypeError("Failed to fetch");
      return Response.json(chat(id));
    };
    const calls = mockFetch({
      "GET /api/chats/a": get("a"),
      "GET /api/chats/b": get("b"),
      "GET /api/chats": () => Response.json([]),
      "PATCH /api/chats/a": patch("a"),
      "PATCH /api/chats/b": patch("b"),
      "POST /api/chats/b/messages": () => sse([]),
      "POST /api/chats/b/withdraw": () => Response.json({ state: "here" }),
      "POST /api/chats/b/tool-approval": () => {
        saved.b!.push("y");
        return Response.json({ ok: true, tool: "y", chat: chat("b") });
      },
    });
    return { saved, asking, held, calls, setDown: (v: boolean) => (down = v) };
  };
  const shown = () => state().chat!.allow_tools;
  /** The open chat has a call of tool y that asks. */
  const asks = () => {
    const call = { id: "t1", name: "y", arguments: {}, status: "needs_approval" as const };
    const m = { id: "a1", parentId: null, role: "assistant" as const, content: "", reasoning: "" };
    const round = { content: "", reasoning: "", calls: [{ ...call, approvalId: "q1" }] };
    const more = { model: "m1", status: "done" as const, createdAt: "", attachments: [] };
    useChat.setState({ messages: { a1: { ...m, ...more, rounds: [round] } }, leafId: "a1" });
  };
  const quietly = (p: Promise<void>) => p.catch(() => {});

  it("a late answer doesn't show a permission that was taken back", async () => {
    const { held, calls } = settingsOf(["x", "y", "z"]);
    await state().open("a");
    const both = [state().update({ ask_tools: ["x"] }), state().update({ ask_tools: ["y"] })];
    held[0]!.take();
    held[1]!.take();
    held[1]!.end();
    await both[1];
    expect(shown()).toEqual(["z"]);
    held[0]!.end();
    await both[0];
    expect(shown()).toEqual(["z"]);
    await new Promise((r) => setTimeout(r, 10)); // looked up
    expect(shown()).toEqual(["z"]);
    const sent = calls.filter((c) => c.method === "PATCH").map((c) => c.body);
    expect(sent).toMatchObject([{ ask_tools: ["x"] }, { ask_tools: ["y"] }]);
  });

  it.each([
    ["refused", "first", false],
    ["refused", "last", false],
    ["refused", "last", true],
    ["lost", "first", false],
    ["lost", "last", false],
    ["lost", "last", true],
  ] as const)(
    "shows a permission that couldn't be taken back (%s, answered %s, then offline: %s)",
    async (how, when, offline) => {
      const { saved, held, setDown } = settingsOf(["x", "y"]);
      await state().open("a");
      const both = [
        quietly(state().update({ ask_tools: ["x"] })),
        quietly(state().update({ ask_tools: ["y"] })),
      ];
      if (how === "lost") held[0]!.take(); // it was saved, but nobody hears of it
      const fail = async () => {
        held[0]!.end(how);
        await both[0];
      };
      if (offline) setDown(true);
      if (when === "first") await fail();
      held[1]!.take();
      held[1]!.end();
      await both[1];
      if (when === "last") {
        expect(shown()).toEqual(saved.a);
        await fail();
      }
      await new Promise((r) => setTimeout(r, 10));
      expect(shown()).toEqual(saved.a);
      expect(shown()).toEqual(how === "lost" ? [] : ["x"]);
    },
  );

  it("taking a permission back in one chat leaves the other's alone", async () => {
    const { held } = settingsOf(["x"]);
    await state().open("a");
    const inA = state().update({ ask_tools: ["x"] });
    await state().open("b");
    const inB = state().update({ system_prompt: "p" });
    held[1]!.take();
    held[1]!.end();
    await inB;
    expect(shown()).toEqual(["x"]);
    asks();
    await state().answerTool("t1", true, true);
    expect(shown()).toEqual(["x", "y"]);
    held[0]!.take();
    held[0]!.end();
    await inA;
    expect(shown()).toEqual(["x", "y"]);
    await state().open("a");
    expect(shown()).toEqual([]);
  });

  /** Loads of chat b wait: `reads` answers each with what was saved when it was asked for. */
  const holdReads = () => {
    const reads: (() => void)[] = [];
    const plain = globalThis.fetch;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      const answer = await plain(url, init);
      if (url === "/api/chats/b" && !(init?.method && init.method !== "GET")) {
        await new Promise<void>((r) => reads.push(r));
      }
      return answer;
    });
    return reads;
  };
  const later = () => new Promise((r) => setTimeout(r, 10));

  it.each(["before", "after"])("an old look (%s) doesn't hide what always runs", async (when) => {
    const { held } = settingsOf(["x"]);
    await state().open("b");
    const reads = holdReads();
    const revoke = quietly(state().update({ ask_tools: ["x"] }));
    held[0]!.end("refused");
    await revoke;
    await vi.waitFor(() => expect(reads).toHaveLength(1));
    asks();
    if (when === "before") reads[0]!();
    await state().answerTool("t1", true, true);
    expect(shown()).toEqual(["x", "y"]);
    reads[0]!();
    await later();
    expect(shown()).toEqual(["x", "y"]);
    // It can still be taken back.
    const again = state().update({ ask_tools: ["y"] });
    held[1]!.take();
    held[1]!.end();
    await again;
    expect(shown()).toEqual(["x"]);
  });

  it.each([
    ["is saved after all", "runs"],
    ["is saved after all", "ends"],
    ["isn't saved", "runs"],
  ])("a lost answer to Always leaves it open until the call is over (%s, %s)", async (how, end) => {
    const { saved, asking } = settingsOf([]);
    asking.push({ id: "q1", always_id: "q1" });
    const plain = globalThis.fetch;
    let follow!: ReadableStreamDefaultController;
    const say = (e: string, d: object) =>
      follow.enqueue(new TextEncoder().encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`));
    let reads = 0;
    let down = false;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (url.endsWith("/messages")) {
        return new Response(new ReadableStream({ start: (c) => void (follow = c) }));
      }
      if (url.endsWith("/tool-approval") || (down && url === "/api/chats/b")) {
        throw new TypeError("Failed to fetch");
      }
      if (url === "/api/chats/b") reads += 1;
      return plain(url, init);
    });
    await state().open("b");
    void state().send("go", sel);
    await vi.waitFor(() => expect(follow).toBeDefined());
    say("message_start", { message_id: "a1", parent_id: "u1", model: "m1" });
    say("tool_call", { round: 0, call_id: "t1", name: "y", arguments: {} });
    say("tool_status", { call_id: "t1", status: "needs_approval", approval_id: "q1" });
    const call = () => state().messages["a1"]?.rounds[0]?.calls[0];
    await vi.waitFor(() => expect(call()?.status).toBe("needs_approval"));
    const before = reads;
    await state().answerTool("t1", true, true);
    await vi.waitFor(() => expect(reads).toBe(before + 1)); // too early
    await later();
    expect(state().maybeAllowed).toEqual(["y"]);
    expect(shown()).toEqual([]);
    vi.useFakeTimers();
    try {
      if (how === "is saved after all") saved.b!.push("y");
      asking.length = 0;
      down = true;
      if (end === "runs") say("tool_status", { call_id: "t1", status: "running" });
      else say("done", { finish_reason: "cancelled" });
      await vi.advanceTimersByTimeAsync(1000);
      expect(state().maybeAllowed).toEqual(["y"]); // it couldn't be looked up
      down = false;
      await vi.advanceTimersByTimeAsync(5000);
      expect(state().maybeAllowed).toEqual([]);
      expect(shown()).toEqual(saved.b);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["is saved after all", "gone", "running"],
    ["is saved after all", "back", "running"],
    ["never gets there", "gone", "running"],
    ["is saved after all", "gone", "over"],
    ["is saved after all", "back", "over"],
    ["is taken back", "back", "running"],
  ])(
    "an Always that fails after its chat was left (%s; %s then; reply %s)",
    async (how, where, at) => {
      const { saved, asking, held, calls } = settingsOf([]);
      asking.push({ id: "q1", always_id: "q1" });
      const plain = globalThis.fetch;
      const streams: ReadableStreamDefaultController[] = [];
      const say = (e: string, d: object) =>
        streams
          .at(-1)!
          .enqueue(new TextEncoder().encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`));
      let fail!: () => void;
      let generating = true;
      const reply = (status: "needs_approval" | "done"): ServerMessage => ({
        ...msg("a1", "u1", "assistant", "", 2, generating ? "streaming" : "done"),
        tool_calls: [
          { content: "", calls: [{ id: "t1", name: "y", arguments: {}, status }] },
        ] as unknown as ServerMessage["tool_calls"],
      });
      const messages = () => [
        msg("u1", null, "user", "go", 1),
        reply(generating ? "needs_approval" : "done"),
      ];
      vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
        if (url.includes("/stream")) {
          return new Response(new ReadableStream({ start: (c) => void streams.push(c) }));
        }
        if (url.endsWith("/tool-approval")) {
          return new Promise<Response>(
            (_, no) => (fail = () => no(new TypeError("Failed to fetch"))),
          );
        }
        const answer = await plain(url, init);
        if (url !== "/api/chats/b" || (init?.method ?? "GET") !== "GET") return answer;
        const full = (await answer.json()) as ChatFull;
        const now = { messages: messages(), active_leaf_id: "a1", generating, generating_id: "a1" };
        return Response.json({ ...full, ...now });
      });
      const begin = async (n: number) => {
        await vi.waitFor(() => expect(streams).toHaveLength(n));
        say("message_start", { message_id: "a1", parent_id: "u1", model: "m1" });
        say("tool_call", { round: 0, call_id: "t1", name: "y", arguments: {} });
        say("tool_status", { call_id: "t1", status: "needs_approval", approval_id: "q1" });
        await vi.waitFor(() =>
          expect(state().messages["a1"]?.rounds[0]?.calls[0]?.approvalId).toBe("q1"),
        );
      };
      await state().open("b");
      await begin(1);
      const answered = state().answerTool("t1", true, true);
      await vi.waitFor(() => expect(fail).toBeDefined());
      await state().open("a");
      const finish = () => {
        if (how === "is saved after all") saved.b!.push("y");
        asking.length = 0;
        if (at === "over") generating = false;
      };
      const comeBack = async () => {
        await state().open("b");
        if (generating) await begin(2);
      };
      if (where === "back") {
        if (at === "over") finish();
        await comeBack();
      }
      fail();
      await answered;
      await later();
      if (where === "gone") {
        expect(state().maybeAllowed).toEqual([]); // of the chat that is open
        if (at === "over") finish();
        await comeBack();
        await later();
      }
      if (at === "running") {
        expect(state().maybeAllowed).toEqual(["y"]);
        expect(shown()).toEqual([]);
        if (how === "is taken back") {
          const back = state().update({ ask_tools: ["y"] });
          asking[0]!.always_id = "w2";
          held[0]!.take();
          held[0]!.end();
          await back;
          await later();
          expect(state().maybeAllowed).toEqual([]);
          // What it says now is what the next "Always allow" answers.
          const status = { call_id: "t1", status: "needs_approval", approval_id: "q1" };
          say("tool_status", { ...status, always_id: "w2" });
          await vi.waitFor(() =>
            expect(state().messages["a1"]?.rounds[0]?.calls[0]?.alwaysId).toBe("w2"),
          );
          vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => plain(url, init));
          await state().answerTool("t1", true, true);
          const { body } = calls.find((c) => c.url.endsWith("/tool-approval"))!;
          expect(body).toMatchObject({ approval_id: "q1", always_id: "w2", always: true });
          return;
        }
        finish();
        say("tool_status", { call_id: "t1", status: "running" });
      }
      await vi.waitFor(() => expect(state().maybeAllowed).toEqual([]));
      await later();
      expect(shown()).toEqual(saved.b);
    },
  );

  it("a chat loaded with old settings doesn't hide what always runs", async () => {
    const { saved } = settingsOf(["x"]);
    const reads = holdReads();
    void state().open("b");
    await vi.waitFor(() => expect(reads).toHaveLength(1));
    reads[0]!();
    await vi.waitFor(() => expect(state().chat?.id).toBe("b"));
    // Its connection breaks: it is loaded again, and a tool is allowed meanwhile.
    void state().send("one", sel);
    await vi.waitFor(() => expect(reads).toHaveLength(2), 5000);
    asks();
    await state().answerTool("t1", true, true);
    expect(saved.b).toEqual(["x", "y"]);
    reads[1]!();
    await later();
    expect(shown()).toEqual(["x", "y"]);
  });

  it("an answer from before it doesn't hide what always runs", async () => {
    const { held } = settingsOf(["x"]);
    await state().open("b");
    const prompt = state().update({ system_prompt: "p" });
    held[0]!.take();
    asks();
    await state().answerTool("t1", true, true);
    held[0]!.end();
    await prompt;
    expect(shown()).toEqual(["x", "y"]);
  });

  it.each([
    ["stopped", "withdrawn"],
    ["stopped", "here"],
    ["not stopped", "withdrawn"],
  ])("finds out about an unsure message after leaving its chat (%s, %s)", async (how, fate) => {
    const file = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
    const files = [file] as Parameters<ReturnType<typeof state>["send"]>[2];
    let saved: ServerMessage[] = [];
    let down = true;
    let checks = 0;
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(meta({ messages: saved, active_leaf_id: saved.at(-1)?.id ?? null })),
      "GET /api/chats/c2": () => Response.json(meta({ id: "c2" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/attachments": () =>
        Response.json({ type: "attachment", id: "f1", name: "a.txt" }),
      "POST /api/chats/c1/withdraw": () => {
        checks += 1;
        if (down) throw new TypeError("Failed to fetch");
        return Response.json({ state: fate });
      },
      "POST /api/chats/c1/stop": () => Response.json({ stopped: false, stopping: false }),
    });
    const plain = globalThis.fetch;
    let id = "";
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      if (!url.endsWith("/messages")) return plain(url, init);
      id = (JSON.parse(init!.body as string) as { new_id: string }).new_id;
      if (how !== "stopped") return Promise.reject(new TypeError("Failed to fetch"));
      return new Promise<Response>((_, no) =>
        init!.signal!.addEventListener("abort", () => no(new DOMException("", "AbortError"))),
      );
    });
    vi.useFakeTimers();
    try {
      await state().open("c1");
      void state().send("a", sel, files);
      await vi.advanceTimersByTimeAsync(100);
      expect(id).not.toBe("");
      if (how === "stopped") state().stop();
      await vi.advanceTimersByTimeAsync(20_000);
      expect(path().at(-1)).toMatchObject({ status: "error", unsure: true });
      expect(checks).toBe(3);
      await state().open("c2");
      await vi.advanceTimersByTimeAsync(10_000);
      expect(state().unsent).toBeNull();
      if (fate === "here") {
        saved = [msg(id, null, "user", "a", 1), msg("r0", id, "assistant", "", 2, "stopped")];
      }
      await state().open("c1"); // still nobody knows
      await vi.advanceTimersByTimeAsync(1000);
      expect(state().unsent).toBeNull();
      down = false;
      await vi.advanceTimersByTimeAsync(20_000);
      const back = fate === "withdrawn" ? { text: "a", files } : null;
      expect(state().takeUnsent()).toEqual(back);
      expect(path().map((m) => m.status)).toEqual(back ? [] : ["done", "stopped"]);
      for (let n = 0; n < 2; n++) {
        await state().open("c2");
        await state().open("c1");
        await vi.advanceTimersByTimeAsync(10_000);
        expect(state().unsent).toBeNull();
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(["the same reply", "a regeneration"])(
    "a stop before the reply had a name is for that reply only (now writes %s)",
    async (now) => {
      const same = now === "the same reply";
      let id = "";
      let close!: () => void;
      let end!: (r: Response) => void;
      const following = () => new Promise<Response>((r) => (end = r));
      const calls = mockFetch({
        "GET /api/chats/c1": () => {
          if (!id) return Response.json(meta());
          const first = msg("a1", id, "assistant", "par", 2, same ? "streaming" : "stopped");
          const second = msg("b1", id, "assistant", "", 3, "streaming");
          const leaf = same ? "a1" : "b1";
          return Response.json(
            meta({
              messages: [msg(id, null, "user", "a", 1), first, ...(same ? [] : [second])],
              active_leaf_id: leaf,
              generating: true,
              generating_id: leaf,
              generating_for: same ? id : "b1",
            }),
          );
        },
        "GET /api/chats": () => Response.json([]),
        "GET /api/chats/c1/stream?message_id=a1": following,
        "GET /api/chats/c1/stream?message_id=b1": following,
        "POST /api/chats/c1/withdraw": () => Response.json({ state: "here" }),
        "POST /api/chats/c1/stop": () => Response.json({ stopped: true, stopping: false }),
        "POST /api/chats/c1/messages": (body) => {
          id = (body as { new_id: string }).new_id;
          return new Response(new ReadableStream({ start: (c) => void (close = () => c.close()) }));
        },
      });
      const stops = () =>
        calls
          .filter((c) => c.url.endsWith("/stop"))
          .map((c) => (c.body as { message_id: string }).message_id);
      await state().open("c1");
      void state().send("a", sel);
      await vi.waitFor(() => expect(close).toBeDefined());
      state().stop();
      await vi.waitFor(() => expect(stops()).toEqual([id]));
      close();
      await vi.waitFor(() => expect(end).toBeDefined());
      await new Promise((r) => setTimeout(r, 50));
      expect(stops()).toEqual(same ? [id, "a1"] : [id]);
      expect(state()).toMatchObject({ streaming: true, stopping: same, stopFailed: false });
      const start = { message_id: same ? "a1" : "b1", parent_id: id, model: "m1" };
      const done = { finish_reason: same ? "cancelled" : "stop" };
      end(
        sse([
          ["message_start", start],
          ["content_delta", { text: "partial" }],
          ["done", done],
        ]),
      );
      await settled();
      expect(path().at(-1)).toMatchObject(
        same ? { id: "a1", status: "stopped" } : { id: "b1", status: "done" },
      );
    },
  );

  it("Stop gives a message back while its chat is being made", async () => {
    const calls = mockFetch({
      "POST /api/chats": () => new Promise<Response>(() => {}),
      "GET /api/chats": () => Response.json([]),
    });
    const sending = state().send("a", sel);
    await vi.waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    state().stop();
    await sending;
    expect(state()).toMatchObject({ streaming: false, stopping: false, messages: {} });
    expect(state().takeUnsent()).toEqual({ text: "a", files: [] });
  });

  it("gives back what wasn't sent when the user leaves the chat and returns", async () => {
    let refuse = true;
    mockFetch({
      "GET /api/chats/c1": () => Response.json(meta()),
      "GET /api/chats/c2": () => Response.json(meta({ id: "c2" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/messages": () =>
        refuse ? Response.json({ detail: "Too long" }, { status: 422 }) : sse([]),
    });
    await state().open("c1");
    await state().send("a", sel);
    const [user, reply] = path();
    expect([user!.content, reply!.error]).toEqual(["a", "Too long"]);
    // What it is changed to counts instead of it.
    await state().edit(user!.id, "b", sel);
    await state().open("c2");
    expect(state().unsent).toBeNull();
    refuse = false;
    await state().open("c1");
    expect(state().takeUnsent()).toEqual({ text: "b", files: [] });
  });

  it("holds a message back when what came during the load isn't shown yet", async () => {
    const answers: ((messages: ServerMessage[]) => void)[] = [];
    let lose!: () => void;
    const calls = mockFetch({
      "GET /api/chats/c1": () =>
        new Promise<Response>((r) =>
          answers.push((messages) => r(Response.json({ ...meta(), messages }))),
        ),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/messages": () =>
        new Promise<Response>((_, no) => (lose = () => no(new TypeError("Failed to fetch")))),
      "POST /api/chats/c1/attachments": () => Response.json({ type: "attachment", id: "f" }),
      "POST /api/chats/c1/withdraw": () => Response.json({ state: "here" }),
    });
    useChat.setState({ chat: meta() });
    const file = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
    const sent = state().send("one", sel, [file] as never);
    state().newChat(); // while the file is uploaded
    await vi.waitFor(() => expect(lose).toBeDefined());
    const opening = state().open("c1");
    await vi.waitFor(() => expect(answers).toHaveLength(1));
    lose();
    await sent; // it is there, and came after what the load will say
    answers[0]!([]);
    await opening;
    await vi.waitFor(() => expect(answers).toHaveLength(2));
    await state().send("two", sel);
    expect(calls.filter((c) => c.url.endsWith("/messages"))).toHaveLength(1);
    expect(state()).toMatchObject({ held: true });
    expect(state().takeUnsent()).toMatchObject({ text: "two" });
  });

  describe("after Stop while the chat is made", () => {
    type Made = { new_id: string; temporary: boolean; system_prompt?: string };
    /** Chats whose making is answered by `answer`. */
    function setUp() {
      const made: { body: Made; answer: () => void }[] = [];
      const calls = mockFetch({
        "POST /api/chats": (body) =>
          new Promise<Response>((r) => {
            const { new_id: id, temporary } = body as Made;
            const answer = () => r(Response.json(meta({ id, temporary }), { status: 201 }));
            made.push({ body: body as Made, answer });
          }),
        "GET /api/chats": () => Response.json([]),
      });
      const messages = () => calls.filter((c) => c.url.endsWith("/messages")).map((c) => c.url);
      return { made, calls, messages };
    }
    const stopped = async (text: string) => {
      const sent = state().send(text, sel);
      await tick();
      state().stop();
      await sent;
      expect(state().takeUnsent()).toMatchObject({ text });
    };

    it.each([true, false])("the next message goes where it should (temporary: %s)", async (now) => {
      const { made, messages } = setUp();
      state().setTemporary(!now);
      await stopped("a");
      state().setTemporary(now);
      void state().send("b", sel);
      await tick();
      made[0]!.answer(); // late, and not wanted any more
      await tick();
      expect(state().chat).toBeNull();
      expect(messages()).toEqual([]);
      expect(made.map((m) => m.body.temporary)).toEqual([!now, now]);
      made[1]!.answer();
      await vi.waitFor(() => expect(messages()).toHaveLength(1));
      expect(messages()[0]).toBe(`/api/chats/${made[1]!.body.new_id}/messages`);
      expect(state().chat).toMatchObject({ id: made[1]!.body.new_id, temporary: now });
    });

    it("a late chat is only opened if it is still wanted", async () => {
      const { made } = setUp();
      await stopped("a");
      state().setTemporary(true);
      made[0]!.answer();
      await tick();
      expect(state()).toMatchObject({ chat: null, temporary: true });
    });

    it("the text stays in the message box when the chat is there", async () => {
      const { made } = setUp();
      await stopped("a");
      const { place, type } = state();
      const files = [{ key: "k", name: "a.txt" }] as never;
      type(place, () => ({ ...nothing("a, and more"), files }));
      made[0]!.answer();
      await vi.waitFor(() => expect(state().chat).not.toBeNull());
      expect(state()).toMatchObject({ place, typed: { text: "a, and more", files } });
      // Another chat has its own.
      state().newChat();
      expect(state().typed).toEqual(nothing());
      type(place, () => nothing("late")); // such as a file that is read by now
      expect(state().typed.text).toBe("");
    });

    /** A chat whose prompt is changed while it is made; `patch` answers saving that. */
    type Patch = (body: object, save: () => Response) => Response | Promise<Response>;
    async function changed(patch: Patch) {
      const has = { system_prompt: null as string | null };
      let make!: () => void;
      let id = "";
      const chat = () => meta({ id, ...has });
      const patches: Record<string, unknown>[] = [];
      const numbers: number[] = [];
      const answers = async (url: string, init: RequestInit = {}) => {
        const body = init.body ? JSON.parse(init.body as string) : {};
        if (url === "/api/chats" && init.method === "POST") {
          id = body.new_id;
          await new Promise<void>((r) => (make = r));
          return Response.json(chat(), { status: 201 });
        }
        if (init.method === "PATCH") {
          const { edit, ...rest } = body;
          patches.push(rest);
          numbers.push(edit.n);
          return patch(rest, () => {
            Object.assign(has, rest);
            return Response.json(chat());
          });
        }
        if (url === `/api/chats/${id}`) {
          return Response.json({ ...chat(), messages: [] });
        }
        if (url.endsWith("/messages")) return new Promise<Response>(() => {});
        return Response.json([]);
      };
      vi.stubGlobal("fetch", answers);
      void state().send("a", sel);
      await tick();
      await state().update({ system_prompt: "Be brief" });
      make();
      await vi.waitFor(() => expect(patches).toHaveLength(1));
      return { patches, has, numbers };
    }
    const shown = () => state().chat!.system_prompt;

    it("settings changed while the chat is made are saved", async () => {
      const { patches } = await changed((_, save) => save());
      expect(patches).toEqual([{ system_prompt: "Be brief" }]); // only what changed
      await vi.waitFor(() => expect(state().unsaved).toBeNull());
      expect(shown()).toBe("Be brief");
    });

    it("those that are refused stay in sight, and can be saved again", async () => {
      let refuse = true;
      const { patches, has } = await changed((_, save) =>
        refuse ? Response.json({ detail: "Oops" }, { status: 500 }) : save(),
      );
      await vi.waitFor(() => expect(state().unsaved).toEqual({ saving: false, error: "Oops" }));
      expect(shown()).toBe("Be brief");
      // A newer one counts instead of it.
      await state().update({ system_prompt: "Be kind" });
      expect([shown(), state().unsaved?.error]).toEqual(["Be kind", "Oops"]);
      refuse = false;
      state().retrySettings();
      await vi.waitFor(() => expect(state().unsaved).toBeNull());
      expect(patches.at(-1)).toEqual({ system_prompt: "Be kind" });
      expect([shown(), has.system_prompt]).toEqual(["Be kind", "Be kind"]);
    });

    it("are saved again by themselves if there is no answer", async () => {
      let first = true;
      const { patches, numbers } = await changed((_, save) => {
        const answer = save();
        if (!first) return answer;
        first = false;
        return Promise.reject(new TypeError("Failed to fetch"));
      });
      await vi.waitFor(() => expect(state().unsaved).toBeNull(), 3000);
      expect(shown()).toBe("Be brief");
      expect(patches).toHaveLength(2);
      expect(numbers[1]).toBeGreaterThan(numbers[0]!); // so the first can't come after it
    });

    it("a late answer leaves a newer change alone", async () => {
      const answer: (() => void)[] = [];
      const { patches, has } = await changed(
        (_, save) => new Promise<Response>((r) => answer.push(() => r(save()))),
      );
      void state().update({ system_prompt: "Be kind" });
      answer[0]!();
      await vi.waitFor(() => expect(patches).toHaveLength(2));
      expect(shown()).toBe("Be kind");
      answer[1]!();
      await vi.waitFor(() => expect(state().unsaved).toBeNull());
      expect([shown(), has.system_prompt]).toEqual(["Be kind", "Be kind"]);
    });

    it("a retry that is on its way can't undo a newer change", async () => {
      const late: (() => void)[] = [];
      let first = true;
      const { patches, has } = await changed((_, save) => {
        if (!first) return new Promise<Response>((r) => late.push(() => r(save())));
        first = false;
        return Response.json({ detail: "Oops" }, { status: 500 });
      });
      await vi.waitFor(() => expect(state().unsaved?.error).toBe("Oops"));
      state().retrySettings();
      void state().update({ system_prompt: "Be kind" });
      await tick();
      expect(patches).toHaveLength(2); // the newer one waits
      late[0]!();
      await vi.waitFor(() => expect(late).toHaveLength(2));
      late[1]!();
      await vi.waitFor(() => expect(state().unsaved).toBeNull());
      expect([shown(), has.system_prompt]).toEqual(["Be kind", "Be kind"]);
    });

    it("the user can go back to what is saved", async () => {
      const { patches } = await changed((body, save) =>
        Object.keys(body).length ? Response.json({ detail: "Oops" }, { status: 500 }) : save(),
      );
      await vi.waitFor(() => expect(state().unsaved?.error).toBe("Oops"));
      state().retrySettings(true);
      await vi.waitFor(() => expect(shown()).toBeNull());
      expect(state().unsaved).toBeNull();
      expect(patches.at(-1)).toEqual({}); // one more, so that no older one can come after it
    });
  });

  describe("an edit whose chat is left", () => {
    const q: ServerMessage = {
      ...{ id: "u1", parent_id: null, role: "user", content: "old", reasoning: null },
      ...{ model_id: null, created_at: "2026-01-01T00:00:00Z" },
    } as never;
    /** `state`: what the backend says of it. */
    async function editAndLeave(said: string, text = "new") {
      let lose!: () => void;
      mockFetch({
        "GET /api/chats/c8": () =>
          Response.json({
            ...meta({ id: "c8" }),
            active_leaf_id: "u1",
            messages: [q],
            generating: false,
          }),
        "GET /api/chats": () => Response.json([]),
        "POST /api/chats/c8/messages": () =>
          new Promise<Response>((_, no) => (lose = () => no(new TypeError("Failed to fetch")))),
        "POST /api/chats/c8/withdraw": () => Response.json({ state: said }),
      });
      await state().open("c8");
      const sent = state().edit("u1", text, sel);
      await vi.waitFor(() => expect(lose).toBeDefined());
      state().newChat();
      lose();
      await sent;
      await settled();
      expect(state()).toMatchObject({ unsent: null, messages: {} });
      await state().open("c8");
    }

    it("is there again, in its place, to be edited again", async () => {
      await editAndLeave("withdrawn");
      const [user, reply] = path();
      expect(user).toMatchObject({ content: "new", parentId: null });
      expect(reply).toMatchObject({ status: "error", error: expect.stringMatching("wasn't sent") });
      expect(state().unsent).toBeNull();
      // Also after going away once more, and once.
      state().newChat();
      await state().open("c8");
      const users = Object.values(state().messages).filter((m) => m.role === "user");
      expect(users.map((m) => m.content).sort()).toEqual(["new", "old"]);
    });

    it("isn't there again if the backend took it", async () => {
      await editAndLeave("here");
      const users = Object.values(state().messages).filter((m) => m.role === "user");
      expect(users.map((m) => m.content)).toEqual(["old"]);
      expect(state().unsent).toBeNull();
    });
  });

  it("Stop goes back to what was on screen", async () => {
    const made = { model_id: "m1", created_at: "2026-01-01T00:00:00Z", reasoning: null };
    const messages = [
      { ...made, id: "u1", parent_id: null, role: "user", content: "old" },
      { ...made, id: "a1", parent_id: "u1", role: "assistant", content: "reply" },
    ];
    let uploading = false;
    mockFetch({
      "GET /api/chats/c9": () =>
        Response.json({ ...meta({ id: "c9" }), active_leaf_id: "a1", messages }),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c9/messages": () => Response.json({ detail: "No" }, { status: 422 }),
      "POST /api/chats/c9/attachments": () => {
        uploading = true;
        return new Promise<Response>(() => {});
      },
    });
    await state().open("c9");
    await state().edit("u1", "new", sel);
    const before = path().map((m) => m.content);
    expect(before).toEqual(["new", ""]);
    const file = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
    const sent = state().send("next", sel, [file] as never);
    await vi.waitFor(() => expect(uploading).toBe(true));
    state().stop();
    await sent;
    expect(path().map((m) => m.content)).toEqual(before);
  });

  it("an edit uploads the files that weren't, and only those", async () => {
    let fail = true;
    const calls = mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/attachments": (body) => {
        const { name } = body as { name: string };
        if (name === "b.txt" && fail) return Response.json({ detail: "No" }, { status: 500 });
        return Response.json({ type: "attachment", id: `id-${name}`, name });
      },
      "POST /api/chats/c1/messages": () =>
        sse([
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ]),
    });
    const file = (name: string) => ({ key: name, name, mime: "text/plain", size: 1, data: "eA==" });
    await state().send("a", sel, [file("a.txt"), file("b.txt"), file("c.txt")] as never);
    const [user] = path();
    expect(calls.filter((c) => c.url.endsWith("/messages"))).toEqual([]);
    fail = false;
    await state().edit(user!.id, "b", sel);
    const uploads = calls.filter((c) => c.url.endsWith("/attachments"));
    const names = uploads.map((c) => (c.body as { name: string }).name);
    expect(names).toEqual(["a.txt", "b.txt", "b.txt", "c.txt"]);
    const sent = calls.find((c) => c.url.endsWith("/messages"))!.body;
    expect(sent).toMatchObject({ content: "b", attachments: ["id-a.txt", "id-b.txt", "id-c.txt"] });
  });

  describe("the folder of a new chat", () => {
    const answers: Record<string, (r: Response) => void> = {};
    beforeEach(() => {
      mockFetch({
        "GET /api/chats": () => Response.json([]),
        "POST /api/folders/check": (body) =>
          new Promise((yes) => (answers[(body as { path: string }).path] = yes)),
      });
      state().newChat();
    });
    const ok = (path: string) => answers[path]!(Response.json({ path: `C:/${path}` }));
    const bad = (path: string) =>
      answers[path]!(Response.json({ detail: `No ${path}` }, { status: 422 }));
    const seen = () => [state().draft.work_dir ?? null, state().temporary, state().folderErr];

    it("counts before it is checked", async () => {
      state().setFolder(" a ");
      expect(seen()).toEqual(["a", false, null]);
      ok("a");
      await vi.waitFor(() => expect(seen()).toEqual(["C:/a", false, null]));
      state().setFolder("b");
      bad("b");
      await vi.waitFor(() => expect(seen()).toEqual(["b", false, "No b"]));
      state().setFolder(null);
      expect(seen()).toEqual([null, false, null]);
    });

    it.each([ok, bad])("a late check changes nothing that was chosen since", async (answer) => {
      state().setFolder("a");
      state().setFolder("b");
      answer("a");
      await tick();
      expect(seen()).toEqual(["b", false, null]);
      state().setTemporary(true);
      answer("b");
      await tick();
      expect(seen()).toEqual([null, true, null]);
      state().setTemporary(false);
      state().setFolder("c");
      state().newChat({ temporary: true });
      answer("c");
      await tick();
      expect(seen()).toEqual([null, true, null]);
    });
  });

  describe("a reply uses the settings as they are shown", () => {
    const off = { web_search: false };
    /** Two finished messages in chat `c10`, and a change of its settings that is on its way. */
    async function saving() {
      const has: Record<string, unknown> = {};
      const answers: ((r?: Response) => void)[] = [];
      const turns: unknown[] = [];
      const chat = () => meta({ id: "c10", active_leaf_id: "b", ...has });
      const reply = (body: unknown) => {
        const { new_id: id, content } = body as { new_id: string; content?: string };
        turns.push([content ?? "again", has.tools ?? null]);
        const user = { id, parent_id: null, role: "user", content, created_at: "2026-01-01" };
        return sse([
          ...(content ? [["user_message", user] as [string, object]] : []),
          ["message_start", { message_id: `r${id}`, parent_id: content ? id : "a", model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ] as never);
      };
      mockFetch({
        "GET /api/chats": () => Response.json([]),
        "GET /api/chats/c10": () =>
          Response.json({
            ...chat(),
            messages: [msg("a", null, "user", "hi", 1), msg("b", "a", "assistant", "yes", 2)],
          }),
        "PATCH /api/chats/c10": (body) =>
          new Promise((yes) =>
            answers.push((r) => {
              if (!r) Object.assign(has, body, { edit: undefined });
              yes(r ?? Response.json(chat()));
            }),
          ),
        "POST /api/chats/c10/messages": reply,
        "POST /api/chats/c10/messages/b/regenerate": reply,
        "POST /api/chats/c10/regenerate": reply,
      });
      state().newChat();
      await state().open("c10");
      void state().update({ tools: off });
      expect(state().chat!.tools).toEqual(off); // shown at once
      await tick();
      return { answers, turns };
    }

    it.each([
      ["a message", () => state().send("more", sel), "more"],
      ["an edit", () => state().edit("a", "changed", sel), "changed"],
      ["another reply", () => state().regenerate("b", sel), "again"],
    ])("%s waits until they are saved", async (_, act, what) => {
      const { answers, turns } = await saving();
      const done = act();
      await tick();
      expect(turns).toEqual([]);
      expect(state().streaming).toBe(true);
      // Also for one that comes meanwhile.
      void state().update({ system_prompt: "Be brief" });
      answers[0]!();
      await vi.waitFor(() => expect(answers).toHaveLength(2));
      expect(turns).toEqual([]);
      answers[1]!();
      await done;
      expect(turns).toEqual([[what, off]]);
    });

    it.each(["refused", "stopped"])("a message comes back if that is %s", async (how) => {
      const { answers, turns } = await saving();
      const done = state().send("more", sel);
      await tick();
      if (how === "stopped") state().stop();
      else answers[0]!(Response.json({ detail: "Oops" }, { status: 500 }));
      await done;
      expect(state().takeUnsent()?.text).toBe("more");
      expect([state().streaming, turns]).toEqual([false, []]);
      expect(state().chat!.tools).toEqual(off);
      if (how === "stopped") answers[0]!();
      else {
        expect(state().unsaved?.error).toBe("Oops");
        const again = state().send("more", sel); // tries to save them once more
        await vi.waitFor(() => expect(answers).toHaveLength(2));
        answers[1]!();
        await again;
        expect(turns).toEqual([["more", off]]);
      }
      await vi.waitFor(() => expect(state().unsaved).toBeNull());
    });

    it("another reply that can't be asked for leaves the old one in sight", async () => {
      const { answers, turns } = await saving();
      const done = state().regenerate("b", sel);
      await tick();
      answers[0]!(Response.json({ detail: "Oops" }, { status: 500 }));
      await done;
      expect(path().map((m) => m.id)).toEqual(["a", "b"]);
      expect([state().streaming, turns]).toEqual([false, []]);
      state().retrySettings();
      await vi.waitFor(() => expect(answers).toHaveLength(2));
      answers[1]!();
      await vi.waitFor(() => expect(state().unsaved).toBeNull());
    });
  });

  it.each(["taken out", "sent again"])("lets go of a file that is stopped and %s", async (how) => {
    let uploads = 0;
    mockFetch({
      "GET /api/chats/c11": () => Response.json(meta({ id: "c11" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c11/attachments": () =>
        uploads++ ? Response.json({ type: "attachment", id: "f1" }) : new Promise(() => {}),
      "POST /api/chats/c11/messages": (body) => {
        const { new_id: id, content } = body as { new_id: string; content: string };
        const user = { id, parent_id: null, role: "user", content, created_at: "2026-01-01" };
        return sse([
          ["user_message", user],
          ["message_start", { message_id: "a11", parent_id: id, model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ]);
      },
    });
    await state().open("c11");
    const ref = await (async () => {
      const f = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
      const sending = state().send("look", sel, [f] as never);
      await tick();
      state().stop();
      await sending;
      const back = state().takeUnsent()!;
      expect(back.files[0] === (f as never)).toBe(true);
      if (how === "sent again") await state().send(back.text, sel, back.files);
      return new WeakRef(f);
    })();
    expect(uploads).toBe(how === "sent again" ? 2 : 1);
    await tick();
    setFlagsFromString("--expose_gc");
    const gc = runInNewContext("gc") as () => void;
    vi.mocked(fetch).mockClear();
    await vi.waitFor(() => {
      gc();
      expect(!ref.deref()).toBe(true);
    });
  });

  it("lets go of a file once its message is there", async () => {
    mockFetch({
      "GET /api/chats/c7": () => Response.json(meta({ id: "c7" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c7/attachments": () => Response.json({ type: "attachment", id: "f1" }),
      "POST /api/chats/c7/messages": (body) => {
        const { new_id: id, content } = body as { new_id: string; content: string };
        const user = { id, parent_id: null, role: "user", content, created_at: "2026-01-01" };
        return sse([
          ["user_message", user],
          ["message_start", { message_id: "a7", parent_id: id, model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ]);
      },
    });
    await state().open("c7");
    const file = () => ({ key: "k", name: "a.png", mime: "image/png", size: 1, data: "eA==" });
    const send = async () => {
      const f = file();
      await state().send("look", sel, [f] as never);
      return new WeakRef(f);
    };
    const ref = await send();
    expect(path().map((m) => m.status)).toEqual(["done", "done"]);
    await settled();
    setFlagsFromString("--expose_gc");
    const gc = runInNewContext("gc") as () => void;
    vi.mocked(fetch).mockClear(); // it has every request
    await vi.waitFor(() => {
      gc();
      expect(!ref.deref()).toBe(true); // a failed check would hold on to it too
    });
  });

  it("a chat that was left while it was kept isn't in doubt once it is opened again", async () => {
    vi.useFakeTimers();
    try {
      const temporary = meta({ id: "t1", temporary: true, as_of: { run: "r", n: 1 } });
      const saved = meta({ id: "t1", as_of: { run: "r", n: 2 } });
      const calls = mockFetch({
        "GET /api/chats/t1": () => Response.json(saved),
        "GET /api/chats": () => Response.json([]),
        "POST /api/chats/t1/keep": () => Promise.reject(new TypeError("Failed to fetch")),
      });
      useChat.setState({ chat: temporary, temporary: true });
      const keeping = state().keep();
      await vi.advanceTimersByTimeAsync(10);
      expect(state().keepState).toBe("unsure");
      state().newChat();
      await state().open("t1");
      await vi.advanceTimersByTimeAsync(20_000);
      await keeping;
      expect(state()).toMatchObject({ keepState: null, temporary: false });
      expect(state().chat?.temporary).toBe(false);
      const tries = calls.filter((c) => c.url.endsWith("/keep"));
      const numbers = tries.map((c) => (c.body as { attempt: number }).attempt);
      expect(numbers.length).toBeGreaterThan(1);
      expect(numbers).toEqual([...new Set(numbers)].sort((a, b) => a - b));
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([500, 507])("says why an answer to a tool call didn't count (%i)", async (status) => {
    let asked = false;
    const error = "The permission couldn't be saved";
    const { replies } = followed(() => Response.json({}));
    const plain = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
      url.endsWith("/tool-approval")
        ? Promise.resolve(Response.json({ detail: error }, { status }))
        : url === "/api/chats/c1" && asked
          ? Promise.resolve(Response.json(meta({ asking: [{ id: "q", always_id: "q" }] })))
          : plain(url, init),
    );
    await state().open("c1");
    void state().send("a", sel);
    await vi.waitFor(() => expect(state().messages["r0"]).toBeDefined());
    replies[0]!.say("tool_call", { round: 0, call_id: "t1", name: "x", arguments: {} });
    const wait = { call_id: "t1", status: "needs_approval", approval_id: "q" };
    replies[0]!.say("tool_status", wait);
    const call = () => state().messages["r0"]!.rounds[0]?.calls[0];
    await vi.waitFor(() => expect(call()?.status).toBe("needs_approval"));
    asked = true;
    await state().answerTool("t1", true, true);
    await vi.waitFor(() => expect(state().answers["q"]).toEqual({ state: "open", error }));
    expect(call()?.status).toBe("needs_approval");
    expect(state().chat!.allow_tools).toEqual([]);
    replies[0]!.say("done", { finish_reason: "stop" });
    replies[0]!.end();
    await settled();
  });

  it("holds a message back while the one before it is loaded, however often that fails", async () => {
    const file = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
    const files = [file] as Parameters<ReturnType<typeof state>["send"]>[2];
    let full: ServerMessage[] = [];
    let state_ = "";
    let loads = 0;
    let answer = "fine" as "fine" | "error" | "nothing";
    const parents: unknown[] = [];
    mockFetch({
      "GET /api/chats/c1": () => {
        loads += 1;
        if (answer === "error") throw new TypeError("Failed to fetch");
        if (answer === "nothing") return new Promise<Response>(() => {});
        return Response.json(meta({ messages: full, active_leaf_id: full.at(-1)?.id ?? null }));
      },
      "GET /api/chats/b": () => Response.json(meta({ id: "b" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/withdraw": () => {
        if (!state_) throw new TypeError("Failed to fetch");
        return Response.json({ state: state_ });
      },
      "POST /api/chats/c1/messages": (body) => {
        const { parent_id, new_id } = body as Record<string, string>;
        parents.push(parent_id ?? null);
        if (parents.length === 1) {
          full = [msg(new_id!, null, "user", "one", 1), msg("r1", new_id!, "assistant", "ok", 2)];
          throw new TypeError("Failed to fetch"); // it gets there all the same
        }
        return sse([
          ["message_start", { message_id: "r2", parent_id: new_id, model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ]);
      },
    });
    vi.useFakeTimers();
    try {
      await state().open("c1");
      void state().send("one", sel);
      await vi.advanceTimersByTimeAsync(10_000);
      expect(path().at(-1)).toMatchObject({ status: "error", unsure: true });
      const later = full;
      full = []; // the backend is slow with it
      await state().open("b");
      await state().open("c1");
      const held = async () => {
        await state().send("two", sel, files);
        expect(parents).toHaveLength(1);
        expect(state()).toMatchObject({ held: true, streaming: false });
        expect(state().takeUnsent()).toEqual({ text: "two", files });
        void state().regenerate("r1", sel);
        expect(parents).toHaveLength(1);
      };
      await held(); // being asked about
      await vi.advanceTimersByTimeAsync(30_000);
      await held(); // that failed, again and again
      answer = "error";
      full = later;
      state_ = "here";
      loads = 0;
      await vi.advanceTimersByTimeAsync(12_000);
      expect(loads).toBeGreaterThan(1);
      await held(); // it is there, but can't be loaded
      answer = "nothing";
      await vi.advanceTimersByTimeAsync(6000);
      await held();
      answer = "fine";
      await vi.advanceTimersByTimeAsync(30_000);
      expect(state()).toMatchObject({ held: false, leafId: "r1", unsent: null });
      void state().send("two", sel);
      await vi.advanceTimersByTimeAsync(100);
      expect(parents).toEqual([null, "r1"]);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["left", "gets its reply"],
    ["left", "gets none"],
    ["opened anew", "gets its reply"],
  ])("holds a message back while a reply is prepared (chat %s, which %s)", async (how, end) => {
    const saved = [msg("u1", null, "user", "one", 1), msg("r1", "u1", "assistant", "ok", 2)];
    const parents: unknown[] = [];
    let preparing = false;
    let asked = 0;
    let id = "x2";
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(meta({ messages: [...saved], active_leaf_id: saved.at(-1)!.id, preparing })),
      "GET /api/chats/b": () => Response.json(meta({ id: "b" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/withdraw": () => {
        asked += 1;
        if (!preparing) throw new TypeError("Failed to fetch");
        return Response.json({ state: "preparing" });
      },
      "POST /api/chats/c1/messages": (body) => {
        const { parent_id, new_id } = body as Record<string, string>;
        parents.push(parent_id);
        if (how === "left" && parents.length === 1) {
          id = new_id!;
          throw new TypeError("Failed to fetch"); // it gets there later
        }
        return sse([
          ["message_start", { message_id: "r3", parent_id: new_id, model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ]);
      },
    });
    vi.useFakeTimers();
    try {
      if (how === "left") {
        await state().open("c1");
        void state().send("two", sel);
        await vi.advanceTimersByTimeAsync(10_000);
        expect(path().at(-1)).toMatchObject({ unsure: true });
        await state().open("b");
      }
      const sent = parents.length;
      preparing = true;
      saved.push(msg(id, "r1", "user", "two", 3));
      await state().open("c1");
      for (let n = 0; n < 3; n++) {
        await vi.advanceTimersByTimeAsync(3000);
        expect(path().at(-1)).toMatchObject({ content: "two" });
        await state().send("three", sel);
        expect(state()).toMatchObject({ held: true, streaming: false });
        expect(state().takeUnsent()).toEqual({ text: "three", files: [] });
      }
      expect(parents).toHaveLength(sent);
      preparing = false;
      if (end === "gets its reply") saved.push(msg("r2", id, "assistant", "done", 4));
      await vi.advanceTimersByTimeAsync(1000);
      const leaf = saved.at(-1)!.id;
      expect(state()).toMatchObject({ held: false, leafId: leaf, unsent: null });
      const before = asked;
      void state().send("three", sel);
      await vi.advanceTimersByTimeAsync(10_000);
      expect(parents.slice(sent)).toEqual([leaf]);
      expect(asked).toBe(before); // nothing is left to find out
      expect(state().unsent).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["before", "is busy"],
    ["after", "is busy"],
    ["before", "has it"],
    ["after", "has it"],
  ])("gives a refused message back once (known %s coming back, chat %s)", async (when, why) => {
    const file = { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" };
    const files = [file] as Parameters<ReturnType<typeof state>["send"]>[2];
    let refuse!: () => void;
    let tell!: () => void;
    const saved: ServerMessage[] = [];
    const calls = mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(meta({ messages: [...saved], active_leaf_id: saved.at(-1)?.id ?? null })),
      "GET /api/chats/b": () => Response.json(meta({ id: "b" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/attachments": () =>
        Response.json({ type: "attachment", id: "f1", name: "a.txt" }),
      "POST /api/chats/c1/messages": (body) => {
        const { new_id } = body as { new_id: string };
        const has = why === "has it";
        if (has) {
          saved.push(msg(new_id, null, "user", "one", 1), msg("r1", new_id, "assistant", "ok", 2));
        }
        const detail = has ? "This was sent already" : "A reply is already being written";
        return new Promise<Response>(
          (r) => (refuse = () => r(Response.json({ detail }, { status: 409 }))),
        );
      },
      "POST /api/chats/c1/withdraw": () =>
        new Promise<Response>(
          (r) =>
            (tell = () => r(Response.json({ state: why === "has it" ? "here" : "withdrawn" }))),
        ),
    });
    const soon = () => new Promise((r) => setTimeout(r, 20));
    await state().open("c1");
    const sent = state().send("One draft", sel, files);
    await vi.waitFor(() => expect(refuse).toBeDefined());
    await state().open("b");
    refuse();
    await sent;
    await vi.waitFor(() => expect(tell).toBeDefined());
    if (when === "before") tell();
    await soon();
    await state().open("c1");
    if (when === "after") {
      await soon();
      expect(state().unsent).toBeNull();
      tell();
    }
    await soon();
    const back = why === "has it" ? null : { text: "One draft", files };
    expect(state().takeUnsent()).toEqual(back);
    await state().open("b");
    await state().open("c1");
    await soon();
    expect(state().unsent).toBeNull();
    expect(calls.filter((c) => c.url.endsWith("/messages"))).toHaveLength(1);
  });

  it.each([
    ["has it", "This was sent already"],
    ["has it", "A reply is already being written in this chat"],
    ["has it", ""],
    ["doesn't", "A reply is already being written in this chat"],
    ["doesn't", ""],
  ])("asks what a conflict means (the backend %s, and says: %s)", async (why, detail) => {
    const has = why === "has it";
    const saved: ServerMessage[] = [];
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(meta({ messages: [...saved], active_leaf_id: saved.at(-1)?.id ?? null })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/messages": (body) => {
        const { new_id } = body as { new_id: string };
        const id = has ? new_id : "other";
        saved.push(msg(id, null, "user", "first", 1), msg("r1", id, "assistant", "ok", 2));
        return detail
          ? Response.json({ detail }, { status: 409 })
          : new Response(null, { status: 409 });
      },
      "POST /api/chats/c1/withdraw": () => Response.json({ state: has ? "here" : "withdrawn" }),
    });
    await state().open("c1");
    await state().send("one", sel);
    await settled();
    await vi.waitFor(() => expect(path().map((m) => m.content)).toEqual(["first", "ok"]));
    expect(state().takeUnsent()).toEqual(has ? null : { text: "one", files: [] });
    expect(state().takeUnsent()).toBeNull();
    expect(Object.keys(state().messages)).toHaveLength(2);
  });

  it("delivers a stop after the chat was left", async () => {
    const { replies, stops } = followed(
      () => Response.json({ stopped: true, stopping: false }),
      false,
    );
    await state().open("c1");
    void state().send("a", sel);
    await vi.waitFor(() => expect(replies).toHaveLength(1));
    const id = path()[0]!.id.slice(4).replaceAll("-", "");
    state().stop();
    state().newChat();
    expect(state()).toMatchObject({ streaming: false, stopping: false, messages: {} });
    // The reply has no name yet: the backend knows it by what was sent.
    await vi.waitFor(() => expect(stops()).toEqual([{ message_id: id }]));
    const { messages } = state();
    replies[0]!.say("user_message", msg("u0", null, "user", "a", 1));
    replies[0]!.say("message_start", { message_id: "r0", parent_id: "u0", model: "m1" });
    await new Promise((r) => setTimeout(r, 20));
    expect(stops()).toHaveLength(1);
    expect(state()).toMatchObject({ streaming: false, stopping: false, chat: null, leafId: null });
    expect(state().messages).toBe(messages);
  });

  it.each([1, 3])(
    "a stop outlives leaving, and a stream that breaks off (try %s)",
    async (nth) => {
      let tries = 0;
      const { replies, stops } = followed(() => {
        if (++tries < nth) throw new TypeError("Failed to fetch");
        return Response.json({ stopped: false, stopping: true });
      }, false);
      await state().open("c1");
      void state().send("a", sel);
      await vi.waitFor(() => expect(replies).toHaveLength(1));
      replies[0]!.say("user_message", msg("u0", null, "user", "a", 1));
      await vi.waitFor(() => expect(state().messages["u0"]).toBeDefined());
      state().stop();
      state().newChat();
      replies[0]!.end();
      await vi.waitFor(() => expect(stops()).toHaveLength(nth), 6000);
      expect(new Set(stops().map((b) => (b as { message_id: string }).message_id))).toEqual(
        new Set(["u0"]),
      );
      expect(state().takeUnsent()).toBeNull();
    },
    8000,
  );

  /** Chat c1 with reply `a1` being written, then as the later `snapshots` say. */
  const reopened = (...snapshots: Partial<ChatFull>[]) => {
    const u1 = msg("u1", null, "user", "one", 1);
    const all = [
      {
        messages: [u1, msg("a1", "u1", "assistant", "par", 2, "streaming")],
        active_leaf_id: "a1",
        generating: true,
        generating_id: "a1",
      },
      ...snapshots,
    ];
    let loads = 0;
    const attach: Record<string, (r: Response) => void> = {};
    const attached = (id: string) => new Promise<Response>((r) => (attach[id] = r));
    const calls = mockFetch({
      "GET /api/chats/c1": () => Response.json(meta(all[Math.min(loads++, all.length - 1)])),
      "GET /api/chats": () => Response.json([]),
      "GET /api/chats/c1/stream?message_id=a1": () => attached("a1"),
      "GET /api/chats/c1/stream?message_id=b1": () => attached("b1"),
      "POST /api/chats/c1/stop": () => Response.json({ stopped: false, stopping: false }),
    });
    const stops = () => calls.filter((c) => c.url.endsWith("/stop")).map((c) => c.body);
    return { u1, attach, stops, loads: () => loads };
  };
  const over = () => new Response(null, { status: 204 });

  it.each(["same reply", "newer reply"])(
    "a stop during reconnection that fails is told about the reply it was for (%s)",
    async (which) => {
      const same = which === "same reply";
      const next = {
        messages: [
          msg("u1", null, "user", "one", 1),
          msg("a1", "u1", "assistant", "partial, whole", 2),
          msg("u2", "a1", "user", "two", 3),
          msg("b1", "u2", "assistant", "", 4, "streaming"),
        ],
        active_leaf_id: "b1",
        generating: true,
        generating_id: "b1",
      };
      const { attach, stops } = same ? reopened() : reopened(next);
      const plain = globalThis.fetch;
      let down = true;
      let gate: (() => void) | null = null;
      vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
        const res = await plain(url, init);
        if (url.endsWith("/stop") && down) return Response.json({}, { status: 503 });
        if (url === "/api/chats/c1" && attach["a1"]) await new Promise<void>((r) => (gate = r));
        return res;
      });
      await state().open("c1");
      await vi.waitFor(() => expect(attach["a1"]).toBeDefined());
      const first = attach["a1"]!;
      vi.useFakeTimers();
      try {
        first(sse([]));
        await vi.advanceTimersByTimeAsync(100);
        expect(gate).not.toBeNull();
        state().stop();
        gate!();
        await vi.advanceTimersByTimeAsync(120_000);
        expect(state()).toMatchObject({ streaming: true, stopping: false, stopFailed: same });
        expect(new Set(stops().map((b) => (b as { message_id: string }).message_id))).toEqual(
          new Set(["a1"]),
        );
        if (same) {
          expect(attach["a1"]).not.toBe(first); // it is followed again
          down = false;
          state().stop();
          expect(state()).toMatchObject({ stopping: true, stopFailed: false });
        }
      } finally {
        vi.useRealTimers();
      }
      attach[same ? "a1" : "b1"]!(sse([["done", { finish_reason: "stop" }]]));
      await settled();
    },
  );

  it.each([false, true])("stops the reply it showed, not the next (left: %s)", async (left) => {
    const next = {
      messages: [
        msg("u1", null, "user", "one", 1),
        msg("a1", "u1", "assistant", "partial, whole", 2),
        msg("u2", "a1", "user", "two", 3),
        msg("b1", "u2", "assistant", "", 4, "streaming"),
      ],
      active_leaf_id: "b1",
      generating: true,
      generating_id: "b1",
    };
    const { attach, stops } = reopened(next);
    await state().open("c1");
    await vi.waitFor(() => expect(attach["a1"]).toBeDefined());
    state().stop();
    if (left) state().newChat();
    await vi.waitFor(() => expect(stops()).toEqual([{ message_id: "a1" }]));
    attach["a1"]!(over()); // it was over, and b1 has begun
    if (left) {
      await new Promise((r) => setTimeout(r, 20));
      expect(state()).toMatchObject({ chat: null, streaming: false });
    } else {
      await vi.waitFor(() => expect(attach["b1"]).toBeDefined());
      expect(state().messages["a1"]).toMatchObject({ content: "partial, whole", status: "done" });
      expect(state()).toMatchObject({ streaming: true, stopping: false });
      attach["b1"]!(
        sse([
          ["message_start", { message_id: "b1", parent_id: "u2", model: "m1" }],
          ["content_delta", { text: "B" }],
          ["done", { finish_reason: "stop" }],
        ]),
      );
      await settled();
      expect(state().messages["b1"]).toMatchObject({ content: "B", status: "done" });
    }
    expect(stops()).toHaveLength(1);
  });

  it("shows a reply that ended before it could be followed", async () => {
    const done = {
      messages: [
        msg("u1", null, "user", "one", 1),
        msg("a1", "u1", "assistant", "partial, whole", 2),
      ],
      active_leaf_id: "a1",
    };
    const { attach, loads } = reopened(done);
    await state().open("c1");
    await vi.waitFor(() => expect(attach["a1"]).toBeDefined());
    attach["a1"]!(over());
    await vi.waitFor(() => expect(state().messages["a1"]!.status).toBe("done"));
    expect(state()).toMatchObject({ streaming: false, leafId: "a1" });
    expect(state().messages["a1"]!.content).toBe("partial, whole");
    expect(loads()).toBe(2);
  });

  it("gives up on a reply that is never there to follow", async () => {
    const { attach, loads } = reopened();
    await state().open("c1");
    for (let n = 0; n < 4; n++) {
      await vi.waitFor(() => expect(attach["a1"]).toBeDefined(), 2000);
      const answer = attach["a1"]!;
      delete attach["a1"];
      answer(over());
    }
    await vi.waitFor(() => expect(state().messages["a1"]!.status).toBe("error"));
    expect(state().streaming).toBe(false);
    expect(loads()).toBe(4);
  });

  const first = ["user_message", msg("u1", null, "user", "one", 1)] as [string, unknown];
  const begun = ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }] as [
    string,
    unknown,
  ];
  it.each([
    ["the user's message", [first]],
    ["the start", [first, begun]],
    ["some of the text", [first, begun, ["content_delta", { text: "p" }]]],
  ] as [string, [string, unknown][]][])(
    "finds out what became of a reply if the stream breaks off after %s",
    async (_, events) => {
      const done = {
        messages: [
          msg("u1", null, "user", "one", 1),
          msg("a1", "u1", "assistant", "partial, whole", 2),
        ],
        active_leaf_id: "a1",
      };
      const { attach, loads } = reopened(done);
      const seen = new Set<string>();
      const stop = useChat.subscribe((s) => seen.add(s.messages["a1"]?.content ?? ""));
      await state().open("c1");
      await vi.waitFor(() => expect(attach["a1"]).toBeDefined());
      attach["a1"]!(sse(events));
      await vi.waitFor(() => expect(state().messages["a1"]!.status).toBe("done"));
      stop();
      expect(state().messages["a1"]!.content).toBe("partial, whole");
      expect(state().streaming).toBe(false);
      expect(loads()).toBe(2);
      // Until there is more to show, the saved text stays.
      if (events.length < 3) expect(seen).toEqual(new Set(["", "par", "partial, whole"]));
    },
  );

  it("gives up on a stream that always breaks off, and keeps the text", async () => {
    const { attach, loads } = reopened();
    await state().open("c1");
    for (let n = 0; n < 4; n++) {
      await vi.waitFor(() => expect(attach["a1"]).toBeDefined(), 2000);
      const answer = attach["a1"]!;
      delete attach["a1"];
      answer(sse([first, begun, ["content_delta", { text: "p" }]]));
    }
    await vi.waitFor(() => expect(state().messages["a1"]!.status).toBe("error"));
    expect(state().messages["a1"]!.content).toBe("par");
    expect(state().streaming).toBe(false);
    expect(loads()).toBe(4);
  });

  /** A backend that remembers what it was sent. `cut`: how the answer to the first is lost. */
  type Cut =
    "no answer" | "empty" | "user_message only" | "started" | "never got there" | "no reply";
  const forgetful = (cut: Cut) => {
    const saved: ServerMessage[] = [];
    const held: (() => void)[] = [];
    let hold = false;
    let down = false;
    let noChat = false;
    let preparing = 0; // how often it says so first
    const answer = (value: () => object) => {
      if (down) throw new TypeError("Failed to fetch");
      const full = () => Response.json(value());
      return hold ? new Promise<Response>((r) => held.push(() => r(full()))) : full();
    };
    const calls = mockFetch({
      "GET /api/chats/c1": () =>
        noChat
          ? Response.json({}, { status: 503 })
          : answer(() => meta({ messages: [...saved], active_leaf_id: saved.at(-1)?.id ?? null })),
      "POST /api/chats/c1/withdraw": (body) =>
        answer(() => {
          if (preparing-- > 0) return { state: "preparing" };
          const { message_id } = body as { message_id: string };
          return { state: saved.some((m) => m.id === message_id) ? "here" : "withdrawn" };
        }),
      "POST /api/chats/c1/attachments": () =>
        answer(() => ({ type: "attachment", id: "f1", name: "a.txt" })),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/messages": (body) => {
        const { content, parent_id, new_id } = body as Record<string, string>;
        const n = saved.length;
        const lost = calls.filter((c) => c.url.endsWith("/messages")).length === 1;
        if (lost && cut === "never got there") throw new TypeError("Failed to fetch");
        const user = msg(new_id!, parent_id ?? null, "user", content!, n);
        const reply = msg(`r${n}`, user.id, "assistant", `on ${content}`, n + 1);
        saved.push(...(lost && cut === "no reply" ? [user] : [user, reply]));
        if (lost && cut === "user_message only") return sse([["user_message", user]]);
        if (lost && cut === "empty") return sse([]);
        if (lost && cut === "started") {
          const start = { message_id: reply.id, parent_id: user.id, model: "m1" };
          return sse([
            ["user_message", user],
            ["message_start", start],
          ]);
        }
        if (lost) throw new TypeError("Failed to fetch");
        return sse([
          ["user_message", user],
          ["message_start", { message_id: reply.id, parent_id: user.id, model: "m1" }],
          ["content_delta", { text: reply.content }],
          ["done", { finish_reason: "stop" }],
        ]);
      },
    });
    const posts = () =>
      calls
        .filter((c) => c.url.endsWith("/messages"))
        .map((c) => c.body as { content: string; parent_id: string | null; new_id: string });
    return {
      posts,
      saved,
      held,
      set: (what: { hold?: boolean; down?: boolean; noChat?: boolean; preparing?: number }) => {
        noChat = what.noChat ?? noChat;
        hold = what.hold ?? hold;
        down = what.down ?? down;
        preparing = what.preparing ?? preparing;
      },
    };
  };
  const quiet = () => vi.waitFor(() => expect(state().streaming).toBe(false), 5000);

  it.each(["no answer", "user_message only"] as const)(
    "finds out whether a message was taken (%s) before the next",
    async (cut) => {
      const { posts, held, saved, set } = forgetful(cut);
      await state().open("c1");
      set({ hold: true });
      const sent = state().send("one", sel);
      await vi.waitFor(() => expect(held).toHaveLength(1));
      expect(state().streaming).toBe(true);
      await state().send("two", sel); // meanwhile
      expect(state().takeUnsent()).toEqual({ text: "two", files: [] });
      expect(posts()).toHaveLength(1);
      set({ hold: false });
      held[0]!();
      await sent;
      await quiet();
      expect(path().map((m) => m.content)).toEqual(["one", "on one"]);
      await state().send("two", sel);
      expect(posts().map((p) => p.parent_id)).toEqual([null, "r0"]);
      expect(saved.map((m) => m.content)).toEqual(["one", "on one", "two", "on two"]);
      expect(path().map((m) => m.content)).toEqual(["one", "on one", "two", "on two"]);
    },
  );

  it("goes on after a message that never got there, which keeps its text", async () => {
    const { posts } = forgetful("never got there");
    await state().open("c1");
    await state().send("one", sel);
    await quiet();
    expect(path().at(0)).toMatchObject({ content: "one" });
    expect(path().at(-1)).toMatchObject({ status: "error", unsure: false });
    await state().send("two", sel);
    expect(posts().map((p) => p.parent_id)).toEqual([null, null]);
    expect(path().map((m) => m.content)).toEqual(["two", "on two"]);
    expect(Object.values(state().messages).some((m) => m.content === "one")).toBe(true);
  });

  it("doesn't send on while the backend can't be asked, and asks again", async () => {
    const { posts, set } = forgetful("no answer");
    await state().open("c1");
    set({ down: true });
    await state().send("one", sel);
    await quiet();
    expect(path().at(-1)).toMatchObject({ status: "error", unsure: true });
    set({ down: false });
    await state().send("two", sel);
    expect(state().takeUnsent()?.text).toBe("two");
    await quiet();
    expect(path().map((m) => m.content)).toEqual(["one", "on one"]);
    await state().send("two", sel);
    expect(posts().map((p) => p.parent_id)).toEqual([null, "r0"]);
  });

  it("isn't held up by a message that has no reply", async () => {
    const { posts, saved } = forgetful("no reply");
    await state().open("c1");
    await state().send("one", sel);
    await quiet();
    expect(path().map((m) => m.status)).toEqual(["done", "error"]);
    await state().send("two", sel);
    expect(posts().map((p) => p.parent_id)).toEqual([null, saved[0]!.id]);
  });

  const pause = (ms = 50) => new Promise((r) => setTimeout(r, ms));

  it("holds the next message back until it knows the reply it follows", async () => {
    const { posts, set } = forgetful("no answer");
    await state().open("c1");
    set({ noChat: true }); // the message was taken, but its chat can't be read
    await state().send("one", sel);
    await quiet();
    expect(path().at(-1)).toMatchObject({ status: "error", unsure: true });
    await state().send("two", sel);
    expect(state().takeUnsent()?.text).toBe("two");
    await quiet(); // still no luck
    await state().edit(path()[0]!.id, "one, again", sel);
    expect(state().takeUnsent()?.text).toBe("one, again");
    await quiet();
    expect(posts()).toHaveLength(1);
    set({ noChat: false });
    state().reconnect();
    await quiet();
    expect(path().map((m) => m.content)).toEqual(["one", "on one"]);
    await state().send("two", sel);
    expect(posts().map((p) => p.parent_id)).toEqual([null, "r0"]);
  }, 12_000);

  it("waits for a message that is still being prepared", async () => {
    const { posts, set } = forgetful("no answer");
    await state().open("c1");
    set({ preparing: 5 }); // longer than it would try without an answer
    await state().send("one", sel);
    await pause(1000);
    expect(state().streaming).toBe(true);
    await quiet();
    expect(path().map((m) => m.content)).toEqual(["one", "on one"]);
    expect(posts()).toHaveLength(1);
  });

  it("never gives back a message whose reply had begun", async () => {
    const { set, saved } = forgetful("started");
    await state().open("c1");
    set({ down: true });
    await state().send("one", sel);
    expect(saved).toHaveLength(2);
    expect(state().streaming).toBe(true); // finding out
    state().newChat();
    await pause(2500);
    set({ down: false });
    await state().open("c1");
    await pause();
    expect(state().unsent).toBeNull();
    expect(path().map((m) => m.content)).toEqual(["one", "on one"]);
  });

  const upload = [
    { key: "k", name: "a.txt", mime: "text/plain", size: 1, data: "eA==" },
  ] as Parameters<ReturnType<typeof state>["send"]>[2];

  it.each(["empty", "no answer", "never got there"] as const)(
    "knows what became of a message sent behind the user's back (%s)",
    async (cut) => {
      const { posts, held, set } = forgetful(cut);
      await state().open("c1");
      set({ hold: true });
      const sent = state().send("one", sel, upload);
      await vi.waitFor(() => expect(held).toHaveLength(1));
      state().newChat();
      set({ hold: false });
      held[0]!();
      await sent;
      expect(posts()).toHaveLength(1);
      await state().open("c1");
      await pause();
      const there = cut !== "never got there";
      expect(path().map((m) => m.content)).toEqual(there ? ["one", "on one"] : []);
      expect(state().takeUnsent()?.text).toBe(there ? undefined : "one");
    },
  );

  it.each(["no answer", "never got there"] as const)(
    "gives an uncertain message back only once it is known (%s)",
    async (cut) => {
      const { held, set } = forgetful(cut);
      await state().open("c1");
      set({ hold: true });
      const sent = state().send("one", sel, upload);
      await vi.waitFor(() => expect(held).toHaveLength(1));
      state().newChat();
      set({ hold: false, down: true });
      held[0]!();
      await sent;
      set({ down: false });
      await state().open("c1");
      await pause();
      const there = cut === "no answer";
      expect(path().map((m) => m.content)).toEqual(there ? ["one", "on one"] : []);
      expect(state().takeUnsent()?.text).toBe(there ? undefined : "one");
    },
  );

  it("gives back a message left before any answer, if it never got there", async () => {
    forgetful("never got there");
    await state().open("c1");
    const plain = globalThis.fetch;
    let fail!: () => void;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
      url.endsWith("/messages")
        ? new Promise((_, no) => (fail = () => no(new TypeError("Failed to fetch"))))
        : plain(url, init),
    );
    const sent = state().send("one", sel);
    await vi.waitFor(() => expect(fail).toBeDefined());
    state().newChat();
    fail();
    await sent;
    await state().open("c1");
    await vi.waitFor(() => expect(state().takeUnsent()?.text).toBe("one"));
  });

  it("gives back a message that never got there if its chat was left", async () => {
    const { held, set } = forgetful("never got there");
    await state().open("c1");
    set({ hold: true });
    void state().send("one", sel);
    await vi.waitFor(() => expect(held).toHaveLength(1));
    state().newChat();
    set({ hold: false });
    held[0]!();
    await state().open("c1");
    await vi.waitFor(() => expect(state().takeUnsent()?.text).toBe("one"), 4000);
  });

  it.each(["204", "error", "prefix"])(
    "gives up on slow connections that bring nothing new (%s), until asked",
    async (how) => {
      const { attach, loads } = reopened();
      let clock = Date.now();
      vi.spyOn(Date, "now").mockImplementation(() => clock);
      const breakOff = async () => {
        await vi.waitFor(() => expect(attach["a1"]).toBeDefined(), 2500);
        const answer = attach["a1"]!;
        delete attach["a1"];
        clock += 60_000;
        if (how === "204") answer(over());
        else if (how === "error") answer(new Response("", { status: 502 }));
        // More than is saved, but the same each time.
        else answer(sse([first, begun, ["content_delta", { text: "partial" }]]));
      };
      await state().open("c1");
      for (let n = 0; n < 4; n++) await breakOff();
      await quiet();
      expect(state().messages["a1"]).toMatchObject({
        status: "error",
        unsure: true,
        content: how === "prefix" ? "partial" : "par",
      });
      const n = loads();
      expect(n).toBeLessThan(7);
      await new Promise((r) => setTimeout(r, 50));
      expect(attach["a1"]).toBeUndefined();

      state().reconnect();
      await vi.waitFor(() => expect(attach["a1"]).toBeDefined());
      attach["a1"]!(
        sse([
          first,
          begun,
          ["content_delta", { text: "partial, whole" }],
          ["done", { finish_reason: "stop" }],
        ]),
      );
      await quiet();
      expect(state().messages["a1"]).toMatchObject({ content: "partial, whole", status: "done" });
      expect(state().messages["a1"]!.unsure).toBeFalsy();
    },
    12_000,
  );

  it.each(["on", "asks", "over"])(
    "keeps what is shown while a reply replays (%s)",
    async (then) => {
      const { attach } = reopened();
      const u1 = msg("u1", null, "user", "one", 1);
      const call = (id: string, status: "done") => ({ id, name: "x", arguments: {}, status });
      const a1 = {
        ...msg("a1", "u1", "assistant", "and then", 2, "streaming"),
        tool_calls: [{ content: "Look:", calls: [call("t1", "done"), call("t2", "done")] }],
      } as ServerMessage;
      const base = globalThis.fetch;
      vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
        url === "/api/chats/c1"
          ? Promise.resolve(
              Response.json(
                meta({
                  messages: [u1, a1],
                  active_leaf_id: "a1",
                  generating: true,
                  generating_id: "a1",
                }),
              ),
            )
          : base(url, init),
      );
      await state().open("c1");
      await vi.waitFor(() => expect(attach["a1"]).toBeDefined());
      let out!: ReadableStreamDefaultController;
      attach["a1"]!(new Response(new ReadableStream({ start: (c) => void (out = c) })));
      const say = async (e: string, d: unknown) => {
        out.enqueue(new TextEncoder().encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`));
        await new Promise((r) => setTimeout(r, 40)); // a pause, after which it is on screen
      };
      const shown = () => {
        const m = state().messages["a1"]!;
        return [m.content, m.rounds.flatMap((r) => r.calls).map((c) => c.status)];
      };
      const before = ["and then", ["done", "done"]];
      const result = (id: string) => ({ call_id: id, ok: true, status: "done", summary: "" });
      const started = (id: string) => ({ round: 0, call_id: id, name: "x", arguments: {} });
      const prefix: [string, unknown][] = [
        begun,
        ["content_delta", { text: "Look:" }],
        ["tool_call", started("t1")],
        ["tool_call", started("t2")],
        ["tool_result", result("t1")],
        ["tool_result", result("t2")],
        ["content_delta", { text: "and" }],
      ];
      for (const [e, d] of prefix.slice(0, then === "on" ? undefined : 5)) {
        await say(e, d);
        expect(shown()).toEqual(before);
      }
      if (then === "on") {
        await say("content_delta", { text: " then more" });
        expect(shown()).toEqual(["and then more", ["done", "done"]]);
        await say("content_delta", { text: "!" });
        expect(shown()[0]).toBe("and then more!");
      } else if (then === "asks") {
        await say("tool_status", { call_id: "t2", status: "needs_approval", approval_id: "q" });
        expect(shown()[1]).toEqual(["done", "needs_approval"]);
        expect(state().messages["a1"]!.rounds[0]!.calls[1]!.approvalId).toBe("q");
      }
      await say("done", { finish_reason: "stop" });
      out.close();
      await quiet();
      expect(state().messages["a1"]!.status).toBe("done");
    },
  );

  it("goes on following a reply it was sent for, if the connection breaks", async () => {
    const saved = {
      messages: [msg("u1", null, "user", "x", 1), msg("a1", "u1", "assistant", "", 2, "streaming")],
      active_leaf_id: "a1",
      generating: true,
      generating_id: "a1",
    };
    let loads = 0;
    mockFetch({
      "GET /api/chats/c1": () => Response.json(meta(loads++ ? saved : {})),
      "GET /api/chats": () => Response.json([]),
      "POST /api/chats/c1/messages": () => sse([first, begun, ["content_delta", { text: "He" }]]),
      "GET /api/chats/c1/stream?message_id=a1": () =>
        sse([
          first,
          begun,
          ["content_delta", { text: "Hello" }],
          ["done", { finish_reason: "stop" }],
        ]),
    });
    await state().open("c1");
    await state().send("x", sel);
    await vi.waitFor(() =>
      expect(state().messages["a1"]).toMatchObject({ content: "Hello", status: "done" }),
    );
    expect(state().streaming).toBe(false);
  });

  it("keeps the branches chosen in several chats apart", async () => {
    const leaf: Record<string, string> = { c1: "u2", b: "u2" };
    const held: Record<string, () => void> = {};
    const messages = [msg("u1", null, "user", "one", 1), msg("u2", null, "user", "two", 2)];
    const get = (id: string) => () =>
      Response.json(meta({ id, messages, active_leaf_id: leaf[id]! }));
    const patch = (id: string) => (body: unknown) =>
      new Promise<Response>((r) => {
        held[id] = () => {
          leaf[id] = (body as { active_leaf_id: string }).active_leaf_id;
          r(Response.json(meta({ id })));
        };
      });
    mockFetch({
      "GET /api/chats/c1": get("c1"),
      "GET /api/chats/b": get("b"),
      "GET /api/chats": () => Response.json([]),
      "PATCH /api/chats/c1": patch("c1"),
      "PATCH /api/chats/b": patch("b"),
    });
    await state().open("c1");
    state().switchBranch("u2", -1);
    await state().open("b");
    state().switchBranch("u2", -1);
    const opened = state().open("c1");
    await new Promise((r) => setTimeout(r, 20));
    held["b"]!();
    await new Promise((r) => setTimeout(r, 20));
    expect(state().loading).toBe(true);
    held["c1"]!();
    await opened;
    expect(state()).toMatchObject({ leafId: "u1", loading: false });
  });

  it("a chat opened again waits for the branch that was chosen in it", async () => {
    let leaf = "u2";
    let save!: () => void;
    const messages = [msg("u1", null, "user", "one", 1), msg("u2", null, "user", "two", 2)];
    const calls = mockFetch({
      "GET /api/chats/c1": () => Response.json(meta({ messages, active_leaf_id: leaf })),
      "GET /api/chats": () => Response.json([]),
      "PATCH /api/chats/c1": () =>
        new Promise<Response>(
          (r) =>
            (save = () => {
              leaf = "u1";
              r(Response.json(meta()));
            }),
        ),
    });
    await state().open("c1");
    state().switchBranch("u2", -1);
    state().newChat();
    const opened = state().open("c1");
    await new Promise((r) => setTimeout(r, 20));
    expect(calls.filter((c) => c.url === "/api/chats/c1" && c.method === "GET")).toHaveLength(1);
    save();
    await opened;
    expect(state().leafId).toBe("u1");
  });

  it.each([false, true])("a refresh keeps the branch the user went to (busy: %s)", async (busy) => {
    const messages = [
      msg("u1", null, "user", "one", 1),
      msg("u2", null, "user", "two", 2),
      ...(busy ? [msg("a2", "u2", "assistant", "", 3, "streaming")] : []),
    ];
    const full = (generating: boolean) =>
      Response.json(meta({ messages: messages.slice(0, 2), active_leaf_id: "u2", generating }));
    let first = true;
    let release: (() => void) | undefined;
    const patches: (() => void)[] = [];
    let follow!: ReadableStreamDefaultController;
    const say = (e: string, d: object) =>
      follow.enqueue(new TextEncoder().encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`));
    let refuse = true;
    const calls = mockFetch({
      "GET /api/chats/c1": () => {
        if (first) {
          first = false;
          return full(false);
        }
        return new Promise<Response>((r) => (release = () => r(full(busy))));
      },
      "GET /api/chats": () => Response.json([]),
      "GET /api/chats/c1/stream": () =>
        new Response(new ReadableStream({ start: (c) => void (follow = c) })),
      "PATCH /api/chats/c1": () =>
        patches.length === 3
          ? Response.json(meta())
          : new Promise<Response>((r) => patches.push(() => r(Response.json(meta())))),
      "POST /api/chats/c1/messages": () =>
        refuse
          ? Response.json({ detail: "Busy" }, { status: 409 })
          : sse([["done", { finish_reason: "stop" }]]),
      "POST /api/chats/c1/withdraw": () => Response.json({ state: "withdrawn" }),
    });
    await state().open("c1");
    const sent = state().send("x", sel);
    await vi.waitFor(() => expect(release).toBeDefined());
    state().switchBranch("u2", -1);
    state().switchBranch("u1", 1);
    state().switchBranch("u2", -1);
    expect(state().leafId).toBe("u1");
    release!();
    await sent;
    expect(state().leafId).toBe("u1");
    // Saved one after the other, so the last one stays.
    const saved = () => calls.filter((c) => c.method === "PATCH").map((c) => c.body);
    for (const n of [1, 2, 3]) {
      await vi.waitFor(() => expect(patches).toHaveLength(n));
      patches[n - 1]!();
    }
    expect(saved()).toEqual(
      ["u1", "u2", "u1"].map((id) => ({ active_leaf_id: id, newest_id: "u2" })),
    );
    if (busy) {
      // The other reply is followed, but doesn't take the user to its branch.
      await vi.waitFor(() => expect(follow).toBeDefined());
      say("message_start", { message_id: "a2", parent_id: "u2", model: "m1" });
      await vi.waitFor(() => expect(state().messages["a2"]).toBeDefined());
      expect(state()).toMatchObject({ leafId: "u1", streaming: true, aside: true });
      state().switchBranch("u1", 1); // to have a look
      expect(state().leafId).toBe("a2");
      state().switchBranch("u2", -1);
      say("done", { finish_reason: "stop" });
      follow.close();
      await settled();
      expect(state()).toMatchObject({ leafId: "u1", aside: false });
    }
    refuse = false;
    await state().send("y", sel);
    const post = calls.filter((c) => c.url.endsWith("/messages")).at(-1)!;
    expect(post.body).toMatchObject({ content: "y", parent_id: "u1" });
  });

  it("stop() asks the backend, which ends the stream as cancelled", async () => {
    let release: (() => void) | undefined;
    const enc = new TextEncoder();
    const calls = mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () =>
        new Response(
          new ReadableStream({
            start(c) {
              c.enqueue(
                enc.encode(
                  'event: message_start\ndata: {"message_id":"a1","parent_id":"u1","model":"m1"}\n\n' +
                    'event: content_delta\ndata: {"text":"partial"}\n\n',
                ),
              );
              release = () => {
                c.enqueue(enc.encode('event: done\ndata: {"finish_reason":"cancelled"}\n\n'));
                c.close();
              };
            },
          }),
        ),
      "POST /api/chats/c1/stop": () => {
        release?.();
        return Response.json({ stopped: true });
      },
      "GET /api/chats": () => Response.json([]),
    });
    void state().send("x", sel);
    await vi.waitFor(() => expect(state().messages["a1"]?.content).toBe("partial"));
    state().stop();
    expect(state()).toMatchObject({ streaming: true, stopping: true });
    await settled();
    expect(state()).toMatchObject({ streaming: false, stopping: false });
    expect(calls.some((c) => c.url === "/api/chats/c1/stop")).toBe(true);
    expect(state().messages["a1"]).toMatchObject({ status: "stopped", content: "partial" });
  });

  it("shows calls that wait their turn, were cut off, and a summary of older messages", async () => {
    let end!: () => void;
    const gate = new Promise<void>((r) => (end = r));
    const enc = new TextEncoder();
    const ev = (e: string, d: unknown) => enc.encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`);
    mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () =>
        new Response(
          new ReadableStream({
            async start(c) {
              c.enqueue(ev("message_start", { message_id: "a1", parent_id: "u1", model: "m1" }));
              c.enqueue(ev("compacting", {}));
              c.enqueue(ev("tool_call", { round: 0, call_id: "t1", name: "x__a", arguments: {} }));
              await gate;
              c.enqueue(
                ev("compacted", { summary: "Earlier: tea.", before: 118_000, after: 30_000 }),
              );
              c.enqueue(ev("stopping", {}));
              const cut = { call_id: "t1", ok: false, status: "unknown", summary: "Interrupted" };
              c.enqueue(ev("tool_result", { ...cut, meta: {} }));
              c.enqueue(ev("done", { finish_reason: "cancelled" }));
              c.close();
            },
          }),
          { headers: { "Content-Type": "text/event-stream" } },
        ),
      "GET /api/chats": () => Response.json([]),
    });
    const sending = state().send("go", sel);
    await vi.waitFor(() =>
      expect(state().messages["a1"]?.rounds[0]?.calls[0]?.status).toBe("queued"),
    );
    expect(state().messages["a1"]!.compacting).toBe(true);
    end();
    await sending;
    const reply = state().messages["a1"]!;
    expect(reply).toMatchObject({
      compacting: false,
      compacted: { summary: "Earlier: tea.", before: 118_000, after: 30_000 },
    });
    expect(reply.rounds[0]!.calls[0]!.status).toBe("unknown");
    expect(state().stopping).toBe(false);
  });

  it("re-attaches to a reply still being written after a reload", async () => {
    mockFetch({
      "GET /api/chats/c1": () =>
        Response.json(
          meta({
            active_leaf_id: "a1",
            generating: true,
            messages: [
              msg("u1", null, "user", "q", 1),
              msg("a1", "u1", "assistant", "", 2, "streaming"),
            ],
          }),
        ),
      "GET /api/chats/c1/stream": () =>
        sse([
          ["user_message", msg("u1", null, "user", "q", 1)],
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["content_delta", { text: "whole reply" }],
          ["done", { finish_reason: "stop" }],
        ]),
      "GET /api/chats": () => Response.json([]),
    });
    await state().open("c1");
    await vi.waitFor(() => expect(state().messages["a1"]?.status).toBe("done"));
    expect(state().messages["a1"]!.content).toBe("whole reply");
    expect(Object.keys(state().messages)).toHaveLength(2);
  });

  it("starts temporary chats as temporary and deletes them on leaving", async () => {
    state().newChat({ temporary: true });
    const calls = mockFetch({
      "POST /api/chats": () => Response.json(meta({ id: "t1", temporary: true }), { status: 201 }),
      "POST /api/chats/t1/messages": () =>
        sse([
          ["user_message", msg("u1", null, "user", "x", 1)],
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ]),
      "GET /api/chats": () => Response.json([]),
      "DELETE /api/chats/t1/temporary": () => new Response(null, { status: 204 }),
    });
    await state().send("x", sel);
    await settled();
    expect(calls[0]!.body).toMatchObject({ temporary: true });
    expect(state().chat?.temporary).toBe(true);

    state().newChat();
    expect(state().chat).toBeNull();
    expect(state().temporary).toBe(false);
    await vi.waitFor(() =>
      expect(calls.some((c) => c.method === "DELETE" && c.url === "/api/chats/t1/temporary")).toBe(
        true,
      ),
    );
  });

  it.each(["saved", "answer lost"])(
    "doesn't delete a temporary chat left while it is kept (%s)",
    async (how) => {
      let asked = 0;
      let answer!: () => void;
      const calls = mockFetch({
        "POST /api/chats": () => Response.json(meta({ id: "t2", temporary: true })),
        "POST /api/chats/t2/messages": () => sse([["done", { finish_reason: "stop" }]]),
        "GET /api/chats": () => Response.json([]),
        "DELETE /api/chats/t2/temporary": () => new Response(null, { status: 204 }),
        "POST /api/chats/t2/keep": () => {
          const kept = Response.json(meta({ id: "t2" }));
          if (asked++ > 0) return kept;
          return new Promise<Response>((yes, no) => {
            answer = () => (how === "saved" ? yes(kept) : no(new TypeError("Failed to fetch")));
          });
        },
      });
      state().newChat({ temporary: true });
      await state().send("x", sel);
      await settled();
      const keep = state().keep();
      void state().keep(); // once is enough
      await vi.waitFor(() => expect(answer).toBeDefined());
      state().newChat();
      answer();
      await keep;
      expect(asked).toBe(how === "saved" ? 1 : 2);
      expect(calls.some((c) => c.method === "DELETE")).toBe(false);
      expect(state().chat).toBeNull();
    },
  );

  it.each(["it was saved", "it wasn't, and can't be", "it is left"])(
    "doesn't call a chat temporary when the answer to keeping it was lost (%s)",
    async (how) => {
      let down = true;
      let asked = 0;
      const calls = mockFetch({
        "POST /api/chats": () => Response.json(meta({ id: "t3", temporary: true })),
        "POST /api/chats/t3/messages": () =>
          sse([
            ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
            ["done", { finish_reason: "stop" }],
          ]),
        "GET /api/chats": () => Response.json([]),
        "DELETE /api/chats/t3/temporary": () => new Response(null, { status: 204 }),
        "POST /api/chats/t3/keep": () => {
          asked += 1;
          // An error that may have come after it was saved is no better than none.
          if (down && asked % 2) return Response.json({ detail: "Oops" }, { status: 500 });
          if (down) throw new TypeError("Failed to fetch");
          return how === "it wasn't, and can't be"
            ? Response.json({ detail: "No room on the disk" }, { status: 507 })
            : Response.json(meta({ id: "t3" }));
        },
      });
      const posts = () => calls.filter((c) => c.url.endsWith("/messages")).length;
      state().newChat({ temporary: true });
      await state().send("x", sel);
      await settled();
      vi.useFakeTimers();
      try {
        const keep = state().keep();
        const error = keep.then(
          () => null,
          (e: Error) => e.message,
        );
        await vi.advanceTimersByTimeAsync(20_000);
        expect(asked).toBeGreaterThan(3);
        expect(state()).toMatchObject({ keepState: "unsure", chat: { temporary: true } });
        await state().send("private", sel);
        expect(state().held).toBe(true);
        expect(state().takeUnsent()).toEqual({ text: "private", files: [] });
        expect(posts()).toBe(1);
        const go = vi.fn(() => state().newChat());
        guardLeave(go);
        expect(go).not.toHaveBeenCalled();
        const { title, body, onConfirm } = useUi.getState().confirm!;
        expect([title, body].join(" ")).toMatch(/isn't known yet whether this chat was saved/);
        if (how === "it is left") {
          void onConfirm();
          expect(state()).toMatchObject({ chat: null, keepState: null });
        }
        down = false;
        await vi.advanceTimersByTimeAsync(6000);
        if (how === "it wasn't, and can't be") {
          expect(await error).toBe("No room on the disk");
          expect(state()).toMatchObject({ keepState: null, held: false });
          expect(state().chat?.temporary).toBe(true);
          void state().send("y", sel);
          await vi.advanceTimersByTimeAsync(100);
          expect(posts()).toBe(2);
          return;
        }
        expect(await error).toBeNull();
        expect(calls.some((c) => c.method === "DELETE")).toBe(false);
        if (how === "it is left") {
          expect(state().chat).toBeNull();
          return;
        }
        expect(state()).toMatchObject({ keepState: null, held: false, temporary: false });
        expect(state().chat).toMatchObject({ id: "t3", temporary: false });
        expect(useUi.getState().chatId).toBe("t3");
      } finally {
        useUi.setState({ confirm: null, chatId: null });
        vi.useRealTimers();
      }
    },
  );

  it("keeps settings picked before the chat exists and sends them on creation", async () => {
    await state().update({ system_prompt: "Be brief.", params: { temperature: 0.3 } });
    const calls = mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () => sse([["done", { finish_reason: "stop" }]]),
      "GET /api/chats": () => Response.json([]),
    });
    await state().send("x", sel);
    await settled();
    expect(calls[0]!.body).toMatchObject({
      system_prompt: "Be brief.",
      params: { temperature: 0.3 },
    });
  });
});

describe("bookmarks", () => {
  const URL = "POST /api/chats/c1/messages/u1/bookmark";
  const opened = async (
    handlers: Parameters<typeof mockFetch>[0],
    stats: ServerMessage["stats"] = null,
  ) => {
    const messages = [
      { ...msg("u1", null, "user", "one", 1), stats },
      msg("a1", "u1", "assistant", "re one", 2),
    ];
    const calls = mockFetch({
      "GET /api/chats/c1": () => Response.json(meta({ messages, active_leaf_id: "a1" })),
      "GET /api/chats": () => Response.json([]),
      ...handlers,
    });
    await state().open("c1");
    return () => calls.filter((c) => c.url.endsWith("/bookmark")).map((c) => c.body);
  };
  const marked = () => !!state().messages.u1?.bookmarked;
  const ok = () => new Response(null, { status: 204 });
  const no = () => Response.json({ detail: "no" }, { status: 500 });

  it("isn't on the message an edit makes", async () => {
    let atSend: unknown = "not sent";
    await opened(
      {
        "POST /api/chats/c1/messages": () => {
          atSend = path()[0]!.bookmarked;
          return sse([
            ["user_message", msg("u2", null, "user", "new", 3)],
            ["message_start", { message_id: "a2", parent_id: "u2", model: "m1" }],
            ["done", { finish_reason: "stop" }],
          ]);
        },
      },
      { bookmarked: true },
    );
    await state().edit("u1", "new", sel);
    await settled();
    expect(atSend).toBeUndefined();
    expect(path()[0]!.content).toBe("new");
    expect(path()[0]!.bookmarked).toBeUndefined();
    expect(marked()).toBe(true); // the one before keeps its own
  });

  it("is taken back if it can't be saved", async () => {
    await opened({ [URL]: no });
    const saving = state().bookmark("u1", true);
    expect(marked()).toBe(true);
    await expect(saving).rejects.toThrow();
    expect(marked()).toBe(false);
  });

  it("is saved as the last click has it", async () => {
    const answers: ((r: Response) => void)[] = [];
    const sent = await opened({ [URL]: () => new Promise<Response>((r) => answers.push(r)) });
    const clicks = [state().bookmark("u1", true)];
    await vi.waitFor(() => expect(answers.length).toBe(1));
    clicks.push(...[false, true, false].map((on) => state().bookmark("u1", on)));
    await tick();
    expect(answers.length).toBe(1); // the others wait for it
    answers[0]!(no()); // an older one that fails changes nothing
    await vi.waitFor(() => expect(answers.length).toBe(2));
    expect(marked()).toBe(false);
    answers[1]!(ok());
    await Promise.all(clicks);
    expect(sent()).toEqual([{ on: true }, { on: false }]);
    expect(marked()).toBe(false);
  });

  it("goes back to what was saved, not to the click before", async () => {
    const replies = [ok, no];
    await opened({ [URL]: () => replies.shift()!() });
    const first = state().bookmark("u1", true);
    await tick();
    const second = state().bookmark("u1", false);
    await first;
    await expect(second).rejects.toThrow();
    expect(marked()).toBe(true);
  });
});
