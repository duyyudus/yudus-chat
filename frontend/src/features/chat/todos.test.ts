import { describe, expect, it } from "vitest";
import type { Msg, ToolCall } from "./store";
import { finished, latestTodos } from "./todos";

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
