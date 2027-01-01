import { describe, expect, it } from "vitest";
import { fromServer, type Msg } from "./store";
import { previewOf, replyStart, turnsOf, turnTitle } from "./turns";

const msg = (role: "user" | "assistant", content: string, more: Partial<Msg> = {}): Msg => ({
  id: content || role,
  parentId: null,
  role,
  content,
  reasoning: "",
  model: null,
  status: "done",
  createdAt: "2027-01-01T10:00:00Z",
  rounds: [],
  attachments: [],
  ...more,
});

describe("turns", () => {
  it("pairs each question with its answer", () => {
    const [a, b, c] = [msg("user", "one"), msg("assistant", "re one"), msg("user", "two")];
    expect(turnsOf([a, b, c])).toEqual([
      { user: a, reply: b },
      { user: c, reply: null },
    ]);
  });

  it("names a turn by what the user said", () => {
    const title = (m: Msg) => turnTitle({ user: m, reply: null });
    expect(title(msg("user", "First\n\n  line"))).toBe("First line");
    expect(title(msg("user", "> a passage\n\nWhy?"))).toBe("Why?");
    expect(title(msg("user", "> a passage"))).toBe("a passage");
    expect(title(msg("user", "", { skill: { name: "minutes", text: "" } }))).toBe("/minutes");
    expect(title(msg("user", ""))).toBe("Message");
  });

  it("shows how the answer starts, as plain text", () => {
    const user = msg("user", "one");
    const preview = (reply: Msg | null) => previewOf(replyStart({ user, reply }));
    expect(preview(msg("assistant", "**Done** in\n\n- two\n- steps"))).toBe(
      "Done in - two - steps",
    );
    const round = { content: "Let me *look*.", reasoning: "", calls: [] };
    expect(preview(msg("assistant", "", { rounds: [round] }))).toBe("Let me look.");
    expect(preview(null)).toBe("");
  });

  it("reads a bookmark from the server", () => {
    const sent = {
      id: "m1",
      parent_id: null,
      role: "user",
      content: "one",
      reasoning: null,
      tool_calls: null,
      model_id: null,
      stats: { bookmarked: true },
      created_at: "2027-01-01T10:00:00Z",
    } as unknown as Parameters<typeof fromServer>[0];
    expect(fromServer(sent)?.bookmarked).toBe(true);
  });
});
