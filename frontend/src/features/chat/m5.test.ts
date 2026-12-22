import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatFull, ServerMessage } from "@/lib/api";
import {
  fileTokens,
  formatBytes,
  looksLikeText,
  prepareFile,
  toBase64,
  type PendingFile,
} from "@/lib/files";
import { chatToMarkdown } from "./actions";
import { contextUsed, replyText } from "./derive";
import { fromServer, useChat, type Msg } from "./store";
import { pathTo } from "./tree";

const sel = { endpointId: "ep1", modelId: "m1" };
type Call = { method: string; url: string; body: unknown };

function sse(events: [string, unknown][]): Response {
  const body = events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join("");
  return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
}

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

const state = () => useChat.getState();

beforeEach(() => {
  useChat.setState({ chat: null });
  state().newChat();
});
afterEach(() => vi.unstubAllGlobals());

const file = (name: string, mime: string): PendingFile => ({
  key: `key-${name}`,
  name,
  mime,
  size: 4,
  data: "AAAA",
  isImage: mime.startsWith("image/"),
  ...(mime.startsWith("image/") ? { previewUrl: "blob:preview" } : {}),
});

describe("attachments", () => {
  it("uploads files after creating the chat, then sends their ids", async () => {
    const att = (id: string, name: string, mime: string) => ({
      type: "attachment" as const,
      id,
      name,
      mime,
      size: 4,
    });
    const calls = mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/attachments": (body) => {
        const b = body as { name: string; mime: string };
        return Response.json(att(`srv-${b.name}`, b.name, b.mime), { status: 201 });
      },
      "POST /api/chats/c1/messages": () =>
        sse([
          [
            "user_message",
            {
              id: "u1",
              parent_id: null,
              role: "user",
              content: [
                { type: "text", text: "look" },
                att("srv-a.png", "a.png", "image/png"),
                att("srv-b.txt", "b.txt", "text/plain"),
              ],
              reasoning: null,
              model_id: null,
              stats: null,
              created_at: "2026-12-18T10:00:01Z",
            } satisfies ServerMessage,
          ],
          ["message_start", { message_id: "a1", parent_id: "u1", model: "m1" }],
          ["content_delta", { text: "A dot." }],
          ["usage", { prompt_tokens: 50, completion_tokens: 3, tok_per_s: 9, context_tokens: 53 }],
          ["done", { finish_reason: "stop" }],
        ]),
    });
    await state().send("look", sel, [file("a.png", "image/png"), file("b.txt", "text/plain")]);
    await vi.waitFor(() => expect(state().streaming).toBe(false));

    const uploads = calls.filter((c) => c.url.endsWith("/attachments"));
    expect(uploads.map((c) => (c.body as { name: string }).name)).toEqual(["a.png", "b.txt"]);
    const sent = calls.find((c) => c.url.endsWith("/messages"))!.body as Record<string, unknown>;
    expect(sent.attachments).toEqual(["srv-a.png", "srv-b.txt"]);

    const user = state().messages["u1"]!;
    expect(user.attachments.map((a) => a.id)).toEqual(["srv-a.png", "srv-b.txt"]);
    // The local preview is kept for the image until the page reloads.
    expect(user.attachments[0]!.previewUrl).toBe("blob:preview");
    const path = pathTo(state().messages, state().leafId);
    expect(contextUsed(path)).toBe(53);
  });

  it("attaches a PDF itself, and says why when it can't be read", async () => {
    mockFetch({ "POST /api/document-text": () => Response.json({ text: "Grüße, PDF" }) });
    const pdf = new File(["%PDF-1.7"], "paper.pdf", { type: "application/pdf" });
    const f = await prepareFile(pdf);
    expect(f).toMatchObject({ name: "paper.pdf", chars: 10, size: 8 });
    expect(f.data).toBe(toBase64(new TextEncoder().encode("%PDF-1.7")));
    expect(fileTokens(f)).toBe(3);
    expect(fileTokens({ ...f, chars: 1_000_000 })).toBe(50_000); // what is sent, not all of it

    mockFetch({
      "POST /api/document-text": () => Response.json({ detail: "It's damaged" }, { status: 422 }),
    });
    await expect(prepareFile(pdf)).rejects.toThrow("paper.pdf: It's damaged");
    const sheet = new File(["PK"], "sales.xlsx");
    mockFetch({ "POST /api/document-text": () => Response.json({ text: "| 1 |" }) });
    expect(await prepareFile(sheet)).toMatchObject({ name: "sales.xlsx", chars: 5 });

    // A scan goes to models that see images.
    mockFetch({ "POST /api/document-text": () => Response.json({ text: "", scan: true }) });
    expect(await prepareFile(pdf, true)).toMatchObject({ name: "paper.pdf", scan: true });
    await expect(prepareFile(pdf, false)).rejects.toThrow("doesn't take images");
  });

  it("edits keep the message's files", async () => {
    const calls = mockFetch({
      "POST /api/chats/c1/messages": () =>
        sse([
          ["message_start", { message_id: "a2", parent_id: "u2", model: "m1" }],
          ["done", { finish_reason: "stop" }],
        ]),
    });
    const m: ServerMessage = {
      id: "u1",
      parent_id: null,
      role: "user",
      content: [{ type: "attachment", id: "f1", name: "x.py", mime: "text/plain", size: 3 }],
      reasoning: null,
      model_id: null,
      stats: null,
      created_at: "2026-12-18T10:00:01Z",
    };
    useChat.setState({
      chat: meta({ active_leaf_id: "u1" }),
      messages: { u1: fromServer(m)! },
      leafId: "u1",
    });
    expect(state().messages["u1"]!.content).toBe("");
    await state().edit("u1", "explain", sel);
    await vi.waitFor(() => expect(state().streaming).toBe(false));
    const sent = calls[0]!.body as Record<string, unknown>;
    expect(sent).toMatchObject({ content: "explain", attachments: ["f1"], parent_id: null });
  });

  it("sends the think switch with the chat's params", async () => {
    const calls = mockFetch({
      "POST /api/chats": () => Response.json(meta(), { status: 201 }),
      "POST /api/chats/c1/messages": () => sse([["done", { finish_reason: "stop" }]]),
    });
    await state().update({ params: { think: "off" } });
    await state().send("hi", sel);
    await vi.waitFor(() => expect(state().streaming).toBe(false));
    expect(calls[0]!.body).toMatchObject({ params: { think: "off" } });
  });
});

describe("helpers", () => {
  it("tells text from binary and encodes base64", () => {
    const enc = new TextEncoder();
    expect(looksLikeText(enc.encode("héllo\nworld"))).toBe(true);
    expect(looksLikeText(new Uint8Array([0x89, 0x50, 0x00, 0x47]))).toBe(false);
    expect(looksLikeText(new Uint8Array([0xff, 0xfe, 0xfd]))).toBe(false);
    expect(toBase64(enc.encode("hi!"))).toBe("aGkh");
    expect([formatBytes(12), formatBytes(2048), formatBytes(3 * 1024 * 1024)]).toEqual([
      "12 B",
      "2 KB",
      "3.0 MB",
    ]);
  });

  it("works out the context used from the latest reply", () => {
    const m = (id: string, role: "user" | "assistant", usage?: Msg["usage"]): Msg => ({
      id,
      parentId: null,
      role,
      content: "",
      reasoning: "",
      model: null,
      status: "done",
      createdAt: "",
      rounds: [],
      attachments: [],
      ...(usage ? { usage } : {}),
    });
    const u = (p: number, c: number, ctx?: number) => ({
      prompt_tokens: p,
      completion_tokens: c,
      tok_per_s: null,
      ...(ctx !== undefined ? { context_tokens: ctx } : {}),
    });
    expect(contextUsed([m("u", "user")])).toBeNull();
    expect(contextUsed([m("a", "assistant", u(100, 20)), m("u", "user")])).toBe(120);
    expect(
      contextUsed([m("a", "assistant", u(100, 20)), m("b", "assistant", u(300, 9, 250))]),
    ).toBe(250);
  });

  it("exports attachments by name and copies every round's text", () => {
    const user: Msg = {
      id: "u",
      parentId: null,
      role: "user",
      content: "what is this",
      reasoning: "",
      model: null,
      status: "done",
      createdAt: "",
      rounds: [],
      attachments: [{ type: "attachment", id: "f", name: "a.png", mime: "image/png", size: 1 }],
    };
    expect(chatToMarkdown("T", [user])).toContain("## You\n\n_Attached: a.png_\n\nwhat is this");
    const reply: Msg = {
      ...user,
      role: "assistant",
      content: "Done.",
      attachments: [],
      rounds: [{ content: "Checking.", reasoning: "", calls: [] }],
    };
    expect(replyText(reply)).toBe("Checking.\n\nDone.");
  });
});
