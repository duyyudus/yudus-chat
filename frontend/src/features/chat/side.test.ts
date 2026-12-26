import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useUi } from "@/app/ui";
import type { ChatMeta } from "@/lib/api";
import { forgetChats } from "./actions";
import { useNotify, watchOpenChat } from "./notify";
import { placePopup, sideName, startSide, useSide } from "./side";
import { selectPath, useChat } from "./store";

const sel = { endpointId: "ep1", modelId: "m1" };
const sides = () => useSide.getState().sides;
const chat = (id = "c1") => sides()[id]!.store.getState();
const texts = (id?: string) => selectPath(chat(id)).map((m) => m.content);

const main = (id: string, over: Partial<ChatMeta> = {}) =>
  useChat.setState({
    chat: { id, temporary: false, params: {}, tools: null, ...over } as ChatMeta,
  });

let calls: { method: string; url: string; body: Record<string, unknown> }[];
/** What the model answers; a promise keeps it writing. */
let answer: (url: string) => string | Promise<string>;

beforeEach(() => {
  calls = [];
  answer = () => "Yunnan.";
  let chats = 0;
  let replies = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const method = init.method ?? "GET";
      const body = typeof init.body === "string" ? JSON.parse(init.body) : {};
      calls.push({ method, url, body });
      if (method === "POST" && url === "/api/chats") {
        const made = { ...body, id: `s${++chats}`, title: "", temporary: true, allow_tools: [] };
        return Response.json(made, { status: 201 });
      }
      if (!url.endsWith("/messages")) return new Response(null, { status: 204 });
      const n = ++replies;
      const text = await answer(url);
      const user = { id: `u${n}`, parent_id: body.parent_id, role: "user", content: body.content };
      const events: [string, unknown][] = [
        ["user_message", user],
        ["message_start", { message_id: `a${n}`, parent_id: `u${n}`, model: "m1" }],
        ["content_delta", { text }],
        ["done", { finish_reason: "stop" }],
      ];
      return new Response(
        events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(""),
      );
    }),
  );
  useSide.setState({ sides: {} });
  main("c1", { tools: { web_search: true }, skills: { pdf: false }, system_prompt: "Be kind." });
  useSide.getState().open({ chatId: "c1", messageId: "m1", quote: "China" });
});
afterEach(() => vi.unstubAllGlobals());

it("is a chat about the passage, with the main chat's settings", async () => {
  await chat().send("Which part?", sel);
  expect(texts()).toEqual(["Which part?", "Yunnan."]);
  expect(calls[0]!.body).toMatchObject({
    side: { chat_id: "c1", message_id: "m1", quote: "China" },
    tools: { web_search: true },
    skills: { pdf: false },
    system_prompt: "Be kind.",
  });
  expect(useChat.getState().chat?.id).toBe("c1");
});

it("follows the main chat's settings until something is asked", async () => {
  await chat().update({ tools: { web_search: false } }); // the user's own choice stays
  main("c1", {
    params: { think: "on" },
    tools: { fetch_page: false },
    skills: null,
    system_prompt: null,
    work_dir: "/project",
  });
  expect(sides().c1!.main?.work_dir).toBe("/project");
  expect(chat().draft).toMatchObject({ params: { think: "on" }, tools: { web_search: false } });
  await chat().send("Which part?", sel);
  // The defaults are said too: what isn't given is taken from the main chat as it is saved.
  expect(calls[0]!.body).toMatchObject({
    params: { think: "on" },
    tools: { web_search: false },
    skills: null,
    system_prompt: null,
  });
  main("c1", { params: { think: "off" } });
  expect(chat().chat?.params).toEqual({ think: "on" });
});

it("takes another passage until something was asked, then starts over", async () => {
  const first = sides().c1!.store;
  useSide.getState().open({ chatId: "c1", messageId: "m2", quote: "tea" });
  expect(sides().c1).toMatchObject({ store: first, passage: { quote: "tea" } });
  await chat().send("Why?", sel);
  expect(calls[0]!.body.side).toMatchObject({ message_id: "m2", quote: "tea" });

  useSide.getState().open({ chatId: "c1", messageId: "m1", quote: "China" });
  expect(texts()).toEqual([]);
  expect(calls[calls.length - 1]).toMatchObject({
    method: "DELETE",
    url: "/api/chats/s1/temporary",
  });
});

it("starts over if the unused one was made already, with what was typed and chosen", async () => {
  let made!: () => void;
  const real = fetch;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/chats") await new Promise<void>((r) => (made = r));
    return real(url, init);
  });
  const first = sides().c1!.store;
  await chat().update({ tools: { web_search: false } });
  const asked = chat().send("Which part?", sel);
  await vi.waitFor(() => expect(made).toBeDefined());
  chat().stop();
  await asked;
  made();
  await vi.waitFor(() => expect(chat().chat?.id).toBe("s1"));
  expect(texts()).toEqual([]);
  vi.stubGlobal("fetch", real);
  chat().type(chat().place, (t) => ({ ...t, text: "Which part?" })); // as the message box does

  // For the same passage it can stay.
  useSide.getState().open({ chatId: "c1", messageId: "m1", quote: "China" });
  expect(sides().c1!.store).toBe(first);

  useSide.getState().open({ chatId: "c1", messageId: "m2", quote: "" });
  expect(sides().c1!.store).not.toBe(first);
  expect(chat().typed.text).toBe("Which part?");
  await vi.waitFor(() => expect(calls.map((c) => c.method)).toContain("DELETE"));
  await chat().send("Which part?", sel);
  const posts = calls.filter((c) => c.method === "POST" && c.url === "/api/chats");
  expect(posts[posts.length - 1]!.body).toMatchObject({
    side: { message_id: "m2", quote: "" },
    tools: { web_search: false },
  });
});

it("asks before a discussion is replaced, by the name it has", async () => {
  const reply = { chatId: "c1", messageId: "m2", quote: "" };
  useUi.setState({ confirm: null });
  startSide(reply); // nothing asked yet
  expect(useUi.getState().confirm).toBeNull();
  expect(sideName(sides().c1!.passage)).toBe("Side chat");
  await chat().send("Why?", sel);

  startSide({ ...reply, quote: "tea" });
  expect(useUi.getState().confirm?.title).toBe("Replace the side chat?");
  expect(texts()).toEqual(["Why?", "Yunnan."]);
  useUi.getState().confirm!.onConfirm();
  expect(texts()).toEqual([]);
  await chat().send("Why?", sel);
  startSide(reply);
  expect(useUi.getState().confirm?.title).toBe("Replace the side question?");
});

it("is named in a notification for what it is about now", async () => {
  const shown: string[] = [];
  class Notification {
    static permission = "granted";
    constructor(_: string, { body }: { body: string }) {
      shown.push(body);
    }
  }
  const listeners = { addEventListener: () => {}, removeEventListener: () => {} };
  vi.stubGlobal("Notification", Notification);
  vi.stubGlobal("window", { Notification, ...listeners });
  vi.stubGlobal("document", { hidden: true, title: "", ...listeners });
  useNotify.setState({ enabled: true });
  const stop = watchOpenChat();
  try {
    useSide.getState().open({ chatId: "c3", messageId: "m1", quote: "tea" });
    useSide.getState().open({ chatId: "c3", messageId: "m2", quote: "" });
    await chat("c3").send("Why?", sel);
    expect(shown).toEqual(["Side chat"]);
    stop();
    await chat("c3").send("And?", sel);
    expect(shown).toHaveLength(1);
  } finally {
    stop();
    useNotify.setState({ enabled: false });
  }
});

it("goes on answering while another chat is open", async () => {
  let finish!: (text: string) => void;
  answer = () => new Promise((r) => (finish = r));
  const asked = chat().send("Which part?", sel);
  await vi.waitFor(() => expect(finish).toBeDefined());
  main("c2");
  useSide.getState().open({ chatId: "c2", messageId: "m9", quote: "coffee" });
  finish("Yunnan.");
  await asked;
  expect(texts("c1")).toEqual(["Which part?", "Yunnan."]);
  expect(texts("c2")).toEqual([]);
});

it("deletes a side chat that was closed while it was being made", async () => {
  const asked = chat().send("Which part?", sel);
  useSide.getState().close("c1");
  await asked;
  expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
    "POST /api/chats",
    "DELETE /api/chats/s1/temporary",
  ]);
});

it("goes with a temporary chat, and with a deleted one", () => {
  main("t1", { temporary: true });
  useSide.getState().open({ chatId: "t1", messageId: "m1", quote: "tea" });
  main("c1");
  expect(Object.keys(sides())).toEqual(["c1"]);
  forgetChats(["c1"]);
  expect(sides()).toEqual({});
});

it("stays in the chat, beside an open preview", () => {
  const size = { width: 520, height: 560 };
  const at = { x: 956, y: 68 };
  const pane = { left: 260, top: 0, right: 1500, bottom: 900 };
  expect(placePopup(pane, size, at)).toMatchObject({ left: 956, top: 68 });
  // Moved over, at its full size.
  const beside = placePopup({ ...pane, right: 900 }, size, at);
  expect(beside).toMatchObject({ left: 372, maxWidth: 520 });
  // Too narrow for it: as wide as the chat.
  const narrow = placePopup({ ...pane, right: 680, bottom: 500 }, size, at);
  expect(narrow).toEqual({ left: 268, top: 8, maxWidth: 404, maxHeight: 484 });
});
