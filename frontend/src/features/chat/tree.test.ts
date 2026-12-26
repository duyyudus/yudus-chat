import { describe, expect, it } from "vitest";
import { groupChats } from "@/features/sidebar/groups";
import { chatToMarkdown, safeFilename } from "./actions";
import type { Msg } from "./store";
import { childrenIndex, newestLeaf, pathTo } from "./tree";

const n = (id: string, parentId: string | null, t: number) => ({
  id,
  parentId,
  createdAt: `2026-12-18T10:00:0${t}Z`,
});

//   a ─ b
//    └─ c ─ d
//        └─ e (newest)
const nodes = Object.fromEntries(
  [n("a", null, 1), n("b", "a", 2), n("c", "a", 3), n("d", "c", 4), n("e", "c", 5)].map((x) => [
    x.id,
    x,
  ]),
);

describe("message tree", () => {
  it("builds the path to a leaf", () => {
    expect(pathTo(nodes, "d").map((x) => x.id)).toEqual(["a", "c", "d"]);
    expect(pathTo(nodes, null)).toEqual([]);
    expect(pathTo(nodes, "missing")).toEqual([]);
  });

  it("indexes children oldest first", () => {
    const idx = childrenIndex(nodes);
    expect(idx.get("a")!.map((x) => x.id)).toEqual(["b", "c"]);
    expect(idx.get("")!.map((x) => x.id)).toEqual(["a"]);
  });

  it("follows the newest child down to a leaf", () => {
    expect(newestLeaf(nodes, "a")).toBe("e");
    expect(newestLeaf(nodes, "b")).toBe("b");
  });
});

describe("sidebar groups", () => {
  it("groups by last activity", () => {
    const now = new Date(2026, 11, 18, 15, 0);
    const at = (d: Date) => ({
      id: d.toISOString(),
      title: "",
      model_id: null,
      pinned: false,
      work_dir: null,
      generating: false,
      generating_id: null,
      needs_approval: false,
      created_at: d.toISOString(),
      updated_at: d.toISOString(),
    });
    const groups = groupChats(
      [
        at(new Date(2026, 11, 18, 9)),
        at(new Date(2026, 11, 17, 23)),
        at(new Date(2026, 11, 13)),
        at(new Date(2026, 10, 25)),
        at(new Date(2025, 5, 1)),
      ],
      now,
    );
    expect(groups.map((g) => [g.label.replace(/\d{4}$/, "Y"), g.chats.length])).toEqual([
      ["Today", 1],
      ["Yesterday", 1],
      ["Previous 7 days", 1],
      ["Previous 30 days", 1],
      [expect.stringMatching(/Y$/), 1],
    ]);
    const old = { ...at(new Date(2020, 1, 1)), pinned: true };
    expect(groupChats([old, at(now)], now).map((g) => g.label)).toEqual(["Pinned", "Today"]);
  });
});

describe("export", () => {
  it("writes the branch as Markdown", () => {
    const m = (role: "user" | "assistant", content: string): Msg => ({
      id: content,
      parentId: null,
      role,
      content,
      attachments: [],
      reasoning: "",
      rounds: [],
      model: role === "assistant" ? "qwen" : null,
      status: "done",
      createdAt: "",
    });
    expect(chatToMarkdown("T", [m("user", "Hi"), m("assistant", "Hello")])).toBe(
      "# T\n\n## You\n\nHi\n\n## qwen\n\nHello\n",
    );
  });

  it("makes safe file names", () => {
    expect(safeFilename('a/b: "c"?')).toBe("a b c.md");
    expect(safeFilename("")).toBe("chat.md");
  });
});
