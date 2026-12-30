import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useUi } from "@/app/ui";
import type { ChatMeta } from "@/lib/api";
import { forgetChats } from "./actions";
import { useNotify, watchOpenChat } from "./notify";
import { MAX_SIDES, placePopup, sideName, sidesOf, startPopup, startSide, useSide } from "./side";
import { selectPath, useChat } from "./store";

const sel = { endpointId: "ep1", modelId: "m1" };
const sides = (id = "c1") => sidesOf(useSide.getState().sides, id);
/** The chat's `n`th side chat. */
const chat = (id = "c1", n = 0) => sides(id)[n]!.store.getState();
const texts = (id?: string, n?: number) => selectPath(chat(id, n)).map((m) => m.content);
const quotes = () => sides().map((s) => s.passage.quote);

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
  useSide.setState({ sides: [] });
  useUi.setState({ confirm: null });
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
  expect(sides()[0]!.main?.work_dir).toBe("/project");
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

it("is one of several, each with its own discussion", async () => {
  useSide.getState().open({ chatId: "c1", messageId: "m2", quote: "tea" });
  let finish!: (text: string) => void;
  answer = (url) => (url.includes("/s1/") ? new Promise((r) => (finish = r)) : "A drink.");
  const first = chat().send("Which part?", sel);
  await vi.waitFor(() => expect(finish).toBeDefined());
  await chat("c1", 1).send("What is it?", sel); // while the first is still answered
  expect(texts("c1", 1)).toEqual(["What is it?", "A drink."]);
  finish("Yunnan.");
  await first;
  expect(texts()).toEqual(["Which part?", "Yunnan."]);
  const made = calls.filter((c) => c.url === "/api/chats").map((c) => c.body.side);
  expect(made).toMatchObject([{ quote: "China" }, { message_id: "m2", quote: "tea" }]);

  main("c1", { work_dir: "/project" });
  expect(sides().map((s) => s.main?.work_dir)).toEqual(["/project", "/project"]);

  useSide.getState().close(sides()[0]!.seq);
  expect(quotes()).toEqual(["tea"]);
  expect(calls.filter((c) => c.method === "DELETE").map((c) => c.url)).toEqual([
    "/api/chats/s1/temporary",
  ]);
});

it("comes to the front when used, or opened again with nothing asked", async () => {
  const first = { chatId: "c1", messageId: "m1", quote: "China" };
  const inFront = () => sides().reduce((a, b) => (a.front > b.front ? a : b)).passage.quote;
  useSide.getState().open({ ...first, quote: "tea" });
  expect(inFront()).toBe("tea");
  expect(sides()[0]!.slot).not.toBe(sides()[1]!.slot);
  useSide.getState().raise(sides()[0]!.seq);
  expect(inFront()).toBe("China");
  startSide({ ...first, quote: "tea" });
  expect(inFront()).toBe("tea");
  expect(sides()).toHaveLength(2);

  await chat().send("Which part?", sel);
  startSide(first);
  expect(quotes()).toEqual(["China", "tea", "China"]);
});

it("takes the place of an unused one when there are too many, else asks", async () => {
  const about = (quote: string) => ({ chatId: "c1", messageId: "m1", quote });
  await chat().send("Which part?", sel);
  for (let n = 2; n <= MAX_SIDES; n++) startSide(about(`${n}`));
  expect(sides()).toHaveLength(MAX_SIDES);
  const type = (n: number) =>
    chat("c1", n).type(chat("c1", n).place, (t) => ({ ...t, text: "Why" }));
  type(1); // typed, not sent: used too
  startSide(about("5"));
  expect(useUi.getState().confirm).toBeNull();
  expect(quotes()).toEqual(["China", "2", "4", "5"]);

  type(2);
  type(3);
  startSide(about("6"));
  expect(quotes()).toEqual(["China", "2", "4", "5"]);
  expect(useUi.getState().confirm?.title).toBe("Replace the oldest side question?");
  void useUi.getState().confirm!.onConfirm();
  expect(quotes()).toEqual(["2", "4", "5", "6"]);
  expect(new Set(sides().map((s) => s.slot)).size).toBe(MAX_SIDES);
  // Another chat has room of its own.
  startSide({ ...about("7"), chatId: "c2" });
  expect(sides("c2").map((s) => sideName(s.passage))).toEqual(["Side question"]);
});

it("has a notification of its own, by its name", async () => {
  const shown: string[] = [];
  const tags: string[] = [];
  const made: Notification[] = [];
  class Notification {
    static permission = "granted";
    onclick = () => {};
    close() {}
    constructor(_: string, { body, tag }: { body: string; tag: string }) {
      shown.push(body);
      tags.push(tag);
      made.push(this);
    }
  }
  const listeners = { addEventListener: () => {}, removeEventListener: () => {} };
  vi.stubGlobal("Notification", Notification);
  const location = { pathname: "/" };
  const history = { pushState: () => {} };
  vi.stubGlobal("window", { Notification, location, history, focus: () => {}, ...listeners });
  vi.stubGlobal("document", { hidden: true, title: "", ...listeners });
  useNotify.setState({ enabled: true });
  const stop = watchOpenChat();
  try {
    useSide.getState().open({ chatId: "c3", messageId: "m1", quote: "tea" });
    useSide.getState().open({ chatId: "c3", messageId: "m2", quote: "" });
    await chat("c3", 1).send("Why?", sel);
    await chat("c3", 0).send("Why?", sel);
    expect(shown).toEqual(["Side chat", "Side question"]);
    expect(new Set(tags).size).toBe(2); // neither takes the other's place

    // A click shows the one it is from, also over the settings.
    main("c3");
    useUi.setState({ view: "settings" });
    made[1]!.onclick();
    const [question, sideChat] = sides("c3");
    expect(question!.front).toBeGreaterThan(sideChat!.front);
    expect(useUi.getState()).toMatchObject({ view: "chat", chatId: "c3" });
    // A temporary chat has no address.
    main("c3", { temporary: true });
    useUi.setState({ view: "settings" });
    made[1]!.onclick();
    expect(useUi.getState()).toMatchObject({ view: "chat", chatId: null, lastChatId: null });
    stop();
    await chat("c3").send("And?", sel);
    expect(shown).toHaveLength(2);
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
  useSide.getState().close(sides()[0]!.seq);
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
  expect(sides("t1")).toEqual([]);
  expect(sides()).toHaveLength(1);
  useSide.getState().open({ chatId: "c1", messageId: "m2", quote: "tea" });
  forgetChats(["c1"]);
  expect(useSide.getState().sides).toEqual([]);
});

it.each(["top-left", "top-right"] as const)("starts %s, every title bar in reach", (corner) => {
  const usual = { width: 520, height: 560 };
  for (const [width, height] of [
    [1240, 900],
    [1016, 720],
    [536, 720],
    [404, 500],
  ] as const) {
    const pane = { left: 260, top: 0, right: 260 + width, bottom: height };
    const all = Array.from({ length: MAX_SIDES }, (_, n) =>
      startPopup(pane, usual, n, usual, corner),
    );
    expect(all[0]!.top).toBe(68);
    if (width > 1000) {
      const inward = all.map(({ left }) =>
        corner === "top-left" ? left - pane.left : pane.right - left - usual.width,
      );
      expect(inward).toEqual([24, 60, 96, 132]);
    }
    for (let n = 1; n < all.length; n++) {
      expect(all[n]!.top - all[n - 1]!.top).toBeGreaterThanOrEqual(24);
      expect(all[n]!.maxHeight).toBeGreaterThanOrEqual(320);
    }
  }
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
