import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatFull, ServerMessage } from "@/lib/api";
import { changesFiles } from "./derive";
import { useChat, siblingsOf } from "./store";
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
const path = () => pathTo(state().messages, state().leafId);

async function settled() {
  await vi.waitFor(() => expect(state().streaming).toBe(false));
}

beforeEach(() => {
  useChat.setState({ chat: null }); // so newChat() has no temporary chat to delete
  state().newChat();
});
afterEach(() => vi.unstubAllGlobals());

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
        return Response.json({ ok: true, tool: "run_python" });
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
      approve: true,
      always: true,
    });
    expect(state().chat!.allow_tools).toEqual(["run_python"]);
    await sending;
    await settled();
    const reply = path()[1]!;
    expect(reply.rounds[0]!.calls[0]).toMatchObject({ status: "done", meta: { result: "2" } });
    expect(reply.content).toBe("It is 2.");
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
    await state().undo("a1", ["a1", "a2"]);
    expect(calls.at(-1)!.body).toEqual({ replies: ["a1", "a2"] });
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
          ["done", { finish_reason: "stop" }],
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
      parent_id: null,
      endpoint_id: "ep1",
      model: "m1",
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
    expect(calls[0]!.body).toEqual({ message_id: "a1", endpoint_id: "ep1", model: "m1" });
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
    await settled();
    expect(path().at(-1)).toMatchObject({ id: "a2", status: "error", content: "par" });
  });

  it("reports a failure to create the chat", async () => {
    mockFetch({
      "POST /api/chats": () => Response.json({ detail: "Endpoint not found" }, { status: 404 }),
    });
    await state().send("x", sel);
    expect(state().streaming).toBe(false);
    expect(path().at(-1)).toMatchObject({ status: "error", error: "Endpoint not found" });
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
    await settled();
    expect(calls.some((c) => c.url === "/api/chats/c1/stop")).toBe(true);
    expect(state().messages["a1"]).toMatchObject({ status: "stopped", content: "partial" });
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
      "DELETE /api/chats/t1": () => new Response(null, { status: 204 }),
    });
    await state().send("x", sel);
    await settled();
    expect(calls[0]!.body).toMatchObject({ temporary: true });
    expect(state().chat?.temporary).toBe(true);

    state().newChat();
    expect(state().chat).toBeNull();
    expect(state().temporary).toBe(false);
    await vi.waitFor(() =>
      expect(calls.some((c) => c.method === "DELETE" && c.url === "/api/chats/t1")).toBe(true),
    );
  });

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
