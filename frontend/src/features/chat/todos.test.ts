import { describe, expect, it } from "vitest";
import type { Msg, ToolCall } from "./store";
import { finished, inTaskList, latestTodos, replyTodos } from "./todos";

const call = (todos: unknown, ok = true): ToolCall =>
  ({ id: "c", name: "todo_write", arguments: {}, status: "done", ok, meta: { todos } }) as ToolCall;

const reply = (calls: ToolCall[]): Msg => ({
  id: "r",
  parentId: "u",
  role: "assistant",
  content: "",
  reasoning: "",
  model: "m",
  status: "done",
  createdAt: "",
  rounds: [{ content: "", reasoning: "", calls }] as Msg["rounds"],
  attachments: [],
});

describe("latestTodos", () => {
  it("takes the last list sent on the path", () => {
    const a = [{ content: "a", status: "in_progress" }];
    const b = [{ content: "a", status: "completed" }];
    expect(latestTodos([reply([call(a)]), reply([call(b)])])).toEqual(b);
    expect(latestTodos([reply([call(a), call(b)])])).toEqual(b);
  });

  it("skips failed calls and replies without a list", () => {
    const a = [{ content: "a", status: "pending" }];
    expect(latestTodos([reply([call(a)]), reply([call("bad", false)]), reply([])])).toEqual(a);
    expect(latestTodos([reply([])])).toBeNull();
  });

  it("knows when the list is finished", () => {
    expect(
      finished([
        { content: "a", status: "completed" },
        { content: "b", status: "cancelled" },
      ]),
    ).toBe(true);
    expect(finished([{ content: "a", status: "pending" }])).toBe(false);
  });
});

describe("replyTodos", () => {
  const a = [{ content: "a", status: "in_progress" }];
  const b = [{ content: "a", status: "completed" }];

  it("takes the reply's last list, also after a failed call or clearing it", () => {
    expect(replyTodos(reply([call(a), call(b), call("bad", false), call([])]))).toEqual([b]);
    expect(replyTodos(reply([call([])]))).toEqual([]);
    expect(replyTodos(reply([]))).toEqual([]);
  });

  it("keeps a finished list when another one follows, not one that was changed", () => {
    const other = [{ content: "x", status: "pending" }];
    const more = [...b, ...other];
    expect(replyTodos(reply([call(a), call(b), call(other)]))).toEqual([b, other]);
    expect(replyTodos(reply([call(b), call([]), call(other)]))).toEqual([b, other]);
    expect(replyTodos(reply([call(a), call(other)]))).toEqual([other]);
    expect(replyTodos(reply([call(b), call(more)]))).toEqual([more]);
  });

  it("leaves calls that failed or ask among the tool calls", () => {
    expect(inTaskList(call(a))).toBe(true);
    expect(inTaskList({ ...call(undefined), status: "running", ok: undefined })).toBe(true);
    expect(inTaskList({ ...call(undefined), status: "needs_approval", ok: undefined })).toBe(false);
    expect(inTaskList(call("bad", false))).toBe(false);
    expect(inTaskList({ ...call(a), name: "draw" })).toBe(false);
  });
});
