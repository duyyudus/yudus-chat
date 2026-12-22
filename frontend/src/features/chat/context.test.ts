import { describe, expect, it } from "vitest";
import { contextNotes } from "./derive";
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
