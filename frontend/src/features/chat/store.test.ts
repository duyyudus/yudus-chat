import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useChat, type AssistantMessage } from "./store";

const sel = { endpointId: "ep1", modelId: "m1" };

function sseResponse(events: [string, unknown][]): Response {
  const body = events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join("");
  return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
}

const lastReply = () => useChat.getState().messages.at(-1) as AssistantMessage;

async function settled() {
  await vi.waitFor(() => expect(useChat.getState().streaming).toBe(false));
}

beforeEach(() => useChat.getState().reset());
afterEach(() => vi.unstubAllGlobals());

describe("chat store", () => {
  it("streams a reply with reasoning, content and usage", async () => {
    const fetchMock = vi.fn(async () =>
      sseResponse([
        ["message_start", { message_id: "x", model: "m1" }],
        ["reasoning_delta", { text: "Hmm. " }],
        ["reasoning_delta", { text: "Ok." }],
        ["content_delta", { text: "Hello" }],
        ["content_delta", { text: " there" }],
        ["usage", { prompt_tokens: 5, completion_tokens: 3, tok_per_s: 42 }],
        ["done", { finish_reason: "stop" }],
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);

    useChat.getState().send("  hi  ", sel);
    await settled();

    const [user, reply] = useChat.getState().messages;
    expect(user).toMatchObject({ role: "user", content: "hi" });
    expect(reply).toMatchObject({
      role: "assistant",
      reasoning: "Hmm. Ok.",
      content: "Hello there",
      status: "done",
      finishReason: "stop",
      usage: { tok_per_s: 42 },
    });
    expect((reply as AssistantMessage).thinkMs).toBeTypeOf("number");

    const body = JSON.parse(
      (fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1].body as string,
    );
    expect(body).toEqual({
      endpoint_id: "ep1",
      model: "m1",
      messages: [{ role: "user", content: "hi" }],
    });
  });

  it("sends earlier turns but not failed replies", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => sseResponse([["error", { message: "HTTP 500: boom" }]])),
    );
    useChat.getState().send("one", sel);
    await settled();
    expect(lastReply()).toMatchObject({ status: "error", error: "HTTP 500: boom" });

    const fetchMock = vi.fn(async () =>
      sseResponse([
        ["content_delta", { text: "ok" }],
        ["done", { finish_reason: "stop" }],
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);
    useChat.getState().retry(sel);
    await settled();
    expect(useChat.getState().messages).toHaveLength(2);
    expect(lastReply()).toMatchObject({ status: "done", content: "ok" });

    useChat.getState().send("two", sel);
    await settled();
    const body = JSON.parse(
      (fetchMock.mock.calls[1] as unknown as [string, RequestInit])[1].body as string,
    );
    expect(body.messages).toEqual([
      { role: "user", content: "one" },
      { role: "assistant", content: "ok" },
      { role: "user", content: "two" },
    ]);
  });

  it("marks a reply cut off when the stream ends without done", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => sseResponse([["content_delta", { text: "par" }]])),
    );
    useChat.getState().send("x", sel);
    await settled();
    expect(lastReply()).toMatchObject({ status: "error", content: "par" });
  });

  it("stop() aborts and keeps the partial reply", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async (_url: string, init: RequestInit) =>
          new Response(
            new ReadableStream({
              start(c) {
                c.enqueue(
                  new TextEncoder().encode('event: content_delta\ndata: {"text":"partial"}\n\n'),
                );
                init.signal?.addEventListener("abort", () =>
                  c.error(new DOMException("Aborted", "AbortError")),
                );
              },
            }),
          ),
      ),
    );
    useChat.getState().send("x", sel);
    await vi.waitFor(() => expect(lastReply().content).toBe("partial"));
    useChat.getState().stop();
    await settled();
    expect(lastReply()).toMatchObject({ status: "stopped", content: "partial" });
  });

  it("reports HTTP errors from the backend", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ detail: "Endpoint not found" }, { status: 404 })),
    );
    useChat.getState().send("x", sel);
    await settled();
    expect(lastReply()).toMatchObject({ status: "error", error: "Endpoint not found" });
  });
});
