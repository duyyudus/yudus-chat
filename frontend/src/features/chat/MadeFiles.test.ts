import { describe, expect, it } from "vitest";
import { madeFileUrl } from "@/lib/api";
import { madeBy } from "./derive";
import type { ToolCall } from "./store";

const call = (files?: { path: string; bytes: number }[]) =>
  ({ id: "c", name: "run_python", meta: files ? { files } : {} }) as unknown as ToolCall;

describe("files made by run_python", () => {
  it("lists each file once, with its last size", () => {
    const calls = [
      call([
        { path: "a.csv", bytes: 1 },
        { path: "b.csv", bytes: 2 },
      ]),
      call(),
      call([{ path: "a.csv", bytes: 9 }]),
    ];
    expect(madeBy(calls)).toEqual([
      { path: "a.csv", bytes: 9 },
      { path: "b.csv", bytes: 2 },
    ]);
  });

  it("has the file tools' files too in the chat's own folder", () => {
    const wrote = {
      id: "w",
      name: "write_file",
      status: "done",
      meta: { path: "map.html", bytes: 5 },
    } as unknown as ToolCall;
    const waiting = { ...wrote, id: "x", status: "needs_approval" } as ToolCall;
    expect(madeBy([wrote])).toEqual([]);
    expect(madeBy([wrote, waiting, call([{ path: "a.csv", bytes: 1 }])], true)).toEqual([
      { path: "map.html", bytes: 5 },
      { path: "a.csv", bytes: 1 },
    ]);
  });

  it("has an address the desktop window accepts", () => {
    const url = madeFileUrl("c1", "out/a..b é.csv");
    expect(url).toMatch(/^\/api\/chats\/c1\/made-files\?path=/);
    expect(url).not.toContain("..");
    expect(new URL(url, "http://x").searchParams.get("path")).toBe("out/a..b é.csv");
  });
});
