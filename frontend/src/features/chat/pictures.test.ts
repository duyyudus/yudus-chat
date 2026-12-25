import { describe, expect, it } from "vitest";
import { picturesOf } from "./pictures";
import type { Msg, ToolCall } from "./store";

const image = (number?: number) => ({ mime_type: "image/png", file: `${number}.png`, number });

function call(id: string, numbers: number[], more: Partial<ToolCall> = {}): ToolCall {
  const { meta, ...rest } = more;
  const images = numbers.map(image);
  return {
    id,
    name: "draw",
    arguments: {},
    status: "done",
    ok: true,
    meta: { images, checked: true, ...meta },
    ...rest,
  };
}

/** Each call is a round of its own. */
const reply = (calls: ToolCall[], more: Partial<Msg> = {}): Msg => ({
  id: "r",
  parentId: "u",
  role: "assistant",
  content: "",
  reasoning: "",
  model: "m",
  status: "streaming",
  createdAt: "",
  rounds: calls.map((c) => ({ content: "", reasoning: "", calls: [c] })),
  attachments: [],
  ...more,
});

/** What shows, as "id: shown | earlier", with "…" while the model checks. */
const view = (m: Msg) =>
  [...picturesOf(m)].map(([id, p]) => {
    const ns = (l: { number?: number }[]) => l.map((i) => i.number).join(",");
    return `${id}: ${p.checking ? "…" : ns(p.shown)} | ${ns(p.earlier)}`;
  });

const again = (n: number, more: Partial<ToolCall> = {}) =>
  call(`c${n}`, [n], { meta: { replaces: [n - 1] }, arguments: { replaces: [n - 1] }, ...more });
const undone = (n: number, status: ToolCall["status"]) =>
  call(`c${n}`, [], { status, ok: undefined, meta: {}, arguments: { replaces: `[${n - 1}]` } });

describe("picturesOf", () => {
  it("waits with a picture until the model has looked at it", () => {
    const c = call("c1", [1]);
    expect(view(reply([c]))).toEqual(["c1: … | "]);
    expect(view(reply([c], { content: "The labels overlap, I'll fix it." }))).toEqual(["c1: … | "]);
    expect(view(reply([c], { content: "x".repeat(300) }))).toEqual(["c1: 1 | "]);
    for (const status of ["done", "stopped", "error"] as const)
      expect(view(reply([c], { status }))).toEqual(["c1: 1 | "]);
  });

  it("doesn't wait for a model that can't see it", () => {
    expect(view(reply([call("c1", [1], { meta: { checked: false } })]))).toEqual(["c1: 1 | "]);
  });

  it("shows only the last version", () => {
    const calls = [call("c1", [1]), again(2), again(3)];
    expect(view(reply(calls))).toEqual(["c1:  | 1", "c2:  | 2", "c3: … | "]);
    expect(view(reply(calls, { status: "done" }))).toEqual(["c1:  | 1", "c2:  | 2", "c3: 3 | "]);
  });

  it("shows both when nothing says that one is the other made again", () => {
    const calls = [call("c1", [1]), call("c2", [2])];
    expect(view(reply(calls, { status: "done" }))).toEqual(["c1: 1 | ", "c2: 2 | "]);
  });

  it("keeps the rest of a call's pictures", () => {
    const calls = [call("c1", [1, 2, 3]), call("c2", [4], { meta: { replaces: [2] } })];
    expect(view(reply(calls, { status: "done" }))).toEqual(["c1: 1,3 | 2", "c2: 4 | "]);
  });

  it("doesn't show the old one while the new one is made", () => {
    for (const status of ["queued", "needs_approval", "running"] as const)
      expect(view(reply([call("c1", [1]), undone(2, status)]))).toEqual(["c1:  | 1"]);
  });

  it("doesn't show a drawing while it is edited", () => {
    const edits = [{ old_text: "a", new_text: "b" }];
    const editing = (args: object, more: Partial<ToolCall> = {}) =>
      call("e", [], { status: "running", ok: undefined, meta: {}, arguments: args, ...more });
    const two = [call("c1", [1]), call("c2", [2])];
    // The one it names, else the last one.
    expect(view(reply([...two, editing({ picture: 1, edits })]))).toEqual(["c1:  | 1", "c2: 2 | "]);
    expect(view(reply([...two, editing({ edits })]))).toEqual(["c1: 1 | ", "c2:  | 2"]);
    // An edit that failed may be tried again.
    const failed = editing({ edits }, { status: "error", ok: false });
    expect(view(reply([...two, failed]))).toEqual(["c1: 1 | ", "c2:  | 2"]);
    expect(view(reply([...two, failed], { status: "done" }))).toEqual(["c1: 1 | ", "c2: 2 | "]);
    // A new drawing takes no one's place, nor does a diagram.
    for (const c of [
      editing({ svg: "<svg/>", edits: [] }),
      editing({ edits }, { name: "diagram" }),
    ])
      expect(view(reply([...two, c]))).toEqual(["c1: 1 | ", "c2: 2 | "]);
    // The last drawing isn't a picture that something else made.
    const chart = call("c2", [2], { name: "run_python" });
    expect(view(reply([two[0]!, chart, editing({ edits })]))).toEqual(["c1:  | 1", "c2: 2 | "]);
  });

  it("brings the old one back if there is no new one", () => {
    const failed = undone(2, "error");
    failed.ok = false;
    const calls = [call("c1", [1]), failed];
    // The model may try again.
    expect(view(reply(calls))).toEqual(["c1:  | 1"]);
    expect(view(reply(calls, { status: "done" }))).toEqual(["c1: 1 | "]);
    const cancelled = [call("c1", [1]), undone(2, "cancelled")];
    expect(view(reply(cancelled, { status: "stopped" }))).toEqual(["c1: 1 | "]);
    const skipped = undone(2, "skipped");
    skipped.ok = false;
    expect(view(reply([call("c1", [1]), skipped]))).toEqual(["c1: 1 | "]);
  });

  it("shows a drawing that came from the cache once", () => {
    const calls = [call("c1", [1]), call("c2", [1], { cached: true })];
    expect(view(reply(calls, { status: "done" }))).toEqual(["c1:  | 1", "c2: 1 | "]);
  });

  it("shows pictures without numbers, as in older chats and from MCP servers", () => {
    const old = (id: string) => call(id, [], { meta: { images: [image()], checked: undefined } });
    const all = [...picturesOf(reply([old("c1"), old("c2")])).values()];
    expect(all.map((p) => p.shown.length)).toEqual([1, 1]);
  });
});
