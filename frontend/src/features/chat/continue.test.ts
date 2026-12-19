import { describe, expect, it } from "vitest";
import { continuationText } from "./continue";
import { useChat } from "./store";

describe("continue in a new chat", () => {
  it("writes the new chat's first message", () => {
    expect(continuationText("Tea history", "  Tea came from China.\n")).toBe(
      "Continuing from an earlier chat, “Tea history”. Summary:\n\nTea came from China.\n\n",
    );
    expect(continuationText("", "Tea.")).toBe(
      "Continuing from an earlier chat. Summary:\n\nTea.\n\n",
    );
  });

  it("opens a new chat with the text and the old chat's settings", () => {
    const draft = {
      system_prompt: "Be brief",
      params: { temperature: 0.2 },
      tools: { run_python: true },
    };
    useChat.getState().newChat({ prefill: "Summary", draft });
    let s = useChat.getState();
    expect(s.prefill).toBe("Summary");
    expect(s.draft).toEqual(draft);
    expect(s.chat).toBeNull();

    useChat.getState().newChat();
    s = useChat.getState();
    expect(s.prefill).toBeNull();
    expect(s.draft).toEqual({ system_prompt: null, params: {}, tools: null });
  });
});
