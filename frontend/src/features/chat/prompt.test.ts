import { expect, it } from "vitest";
import { promptText, promptTitles } from "./prompt";

it("shows everything a message says", () => {
  expect(promptText({ role: "user", content: "Hi" })).toBe("Hi");
  const image_url = { url: "[image/png, 3 KB, not shown here]" };
  expect(
    promptText({
      role: "user",
      content: [
        { type: "image_url", image_url },
        { type: "text", text: "What is it?" },
      ],
    }),
  ).toBe("[image/png, 3 KB, not shown here]\n\nWhat is it?");
  expect(
    promptText({
      role: "assistant",
      content: "",
      reasoning_content: "Hm",
      tool_calls: [{ id: "a", function: { name: "calculate", arguments: '{"x":1}' } }],
    }),
  ).toBe('[Thinking]\nHm\n\n[Calls calculate]\n{"x":1}');
});

it("names a result after the latest call with its id", () => {
  const call = (name: string) => ({
    role: "assistant",
    tool_calls: [{ id: "call_0", function: { name, arguments: "{}" } }],
  });
  const result = { role: "tool", tool_call_id: "call_0", content: "x" };
  const messages = [call("web_search"), result, call("fetch_page"), result];
  expect(promptTitles(messages)).toEqual([
    "Assistant",
    "Tool result: web_search",
    "Assistant",
    "Tool result: fetch_page",
  ]);
});
