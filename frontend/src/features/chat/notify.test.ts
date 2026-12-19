import { describe, expect, it } from "vitest";
import type { ChatSummary } from "@/lib/api";
import { listNews } from "./notify";

const chat = (id: string, patch: Partial<ChatSummary> = {}): ChatSummary => ({
  id,
  title: id.toUpperCase(),
  model_id: null,
  pinned: false,
  generating: false,
  needs_approval: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  ...patch,
});

describe("listNews", () => {
  const writing = [chat("a", { generating: true }), chat("b", { generating: true })];

  it("reports replies that finished in chats that aren't open", () => {
    expect(listNews(writing, [chat("a"), chat("b")], "b")).toEqual([
      { kind: "finished", chatId: "a", title: "A" },
    ]);
  });

  it("reports a tool waiting for approval once", () => {
    const asking = [chat("a", { generating: true, needs_approval: true })];
    expect(listNews(writing, asking, null).map((n) => n.kind)).toEqual(["approval"]);
    expect(listNews(asking, asking, null)).toEqual([]);
  });

  it("stays quiet for deleted chats and the first list", () => {
    expect(listNews(writing, [], null)).toEqual([]);
    expect(listNews([], writing, null)).toEqual([]);
  });
});
