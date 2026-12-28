import { describe, expect, it } from "vitest";
import { contextNotes, contextTip, contextUse } from "./derive";
import type { Msg } from "./store";

const reply = (over: Partial<Msg>): Msg => ({
  id: "r",
  parentId: "u",
  role: "assistant",
  content: "text",
  reasoning: "",
  model: "m",
  status: "done",
  createdAt: "",
  rounds: [],
  attachments: [],
  ...over,
});

const usage = (context_tokens: number) => ({
  prompt_tokens: null,
  completion_tokens: null,
  tok_per_s: null,
  context_tokens,
});

describe("contextNotes", () => {
  it("says nothing for a normal reply", () => {
    expect(contextNotes(reply({ finishReason: "stop" }), 32768)).toEqual([]);
  });

  it("tells a full context from max tokens", () => {
    const full = reply({ finishReason: "length", usage: usage(32700) });
    expect(contextNotes(full, 32768)).toEqual(["context full"]);
    const short = reply({ finishReason: "length", usage: usage(9000) });
    expect(contextNotes(short, 32768)).toEqual(["hit max tokens"]);
    expect(contextNotes(full, null)).toEqual(["hit max tokens"]);
  });

  it("mentions tool calls that were shortened", () => {
    expect(contextNotes(reply({ contextTrimmed: 1 }), null)).toEqual([
      "1 older tool call shortened to fit",
    ]);
    expect(contextNotes(reply({ contextTrimmed: 3 }), null)).toEqual([
      "3 older tool calls shortened to fit",
    ]);
  });
});

describe("the context meter", () => {
  it("lists what fills the context", () => {
    const parts = { system: 2000, tools: 6000, messages: 65, replies: 1700 };
    const m = reply({ usage: { ...usage(9765), context_parts: parts } });
    expect(contextUse([m])).toEqual({ used: 9765, parts });
    expect(contextTip(9765, 524_000, parts).split("\n").slice(1)).toEqual([
      "System prompt\t~2k\t--color-part-system\t2000",
      "Tool definitions\t~6k\t--color-part-tools\t6000",
      "Your messages and files\t~65\t--color-part-messages\t65",
      "Replies\t~1.7k\t--color-part-replies\t1700",
      "Free\t514k",
    ]);
  });

  it("says when the system prompt's share isn't known", () => {
    expect(contextTip(500, null, { fixed: 0, replies: 400 }).split("\n").slice(1)).toEqual([
      "System prompt and tools\tnot known",
      "Replies\t~400\t--color-part-replies\t400",
    ]);
  });

  it("shows only the total for replies from before that", () => {
    expect(contextUse([reply({ usage: usage(50) })])).toEqual({ used: 50, parts: null });
    expect(contextTip(50, 100, null)).toBe("Context: 50 of 100 tokens (50%)");
  });
});
