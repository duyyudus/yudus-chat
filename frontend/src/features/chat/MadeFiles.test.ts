import { describe, expect, it } from "vitest";
import { madeFileUrl } from "@/lib/api";
import { changesFiles, madeBy, pageMade } from "./derive";
import type { Msg, ToolCall } from "./store";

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

  it("doesn't take the counts of listings and searches for files", () => {
    const listed = (name: string, files: number) =>
      ({ id: name, name, status: "done", meta: { path: ".", files } }) as unknown as ToolCall;
    const calls = [listed("list_files", 3), listed("search_files", 0)];
    expect(madeBy(calls, true)).toEqual([]);
    expect(madeBy(calls)).toEqual([]);
  });

  it("has a helper's report if it was saved", () => {
    const helper = (meta: object) =>
      ({ id: "t", name: "task", status: "done", meta }) as unknown as ToolCall;
    const reply = (c: ToolCall) => ({ rounds: [{ calls: [c] }] }) as unknown as Msg;
    const saved = helper({ steps: [], report: "So.", path: "notes/a.md", bytes: 4 });
    expect(madeBy([saved], true)).toEqual([{ path: "notes/a.md", bytes: 4 }]);
    expect(changesFiles(reply(saved))).toBe(true);
    const told = helper({ steps: [], report: "So." });
    expect(madeBy([told], true)).toEqual([]);
    expect(changesFiles(reply(told))).toBe(false);
  });

  it("opens the page a reply made", () => {
    const reply = (...files: [string, string, string?][]) =>
      ({
        rounds: files.map(([name, path, status = "done"]) => ({
          calls: [{ id: path, name, status, meta: { path } }],
        })),
      }) as unknown as Msg;
    expect(pageMade(reply(["write_file", "map.html"], ["write_file", "notes.md"]))).toBe(
      "map.html",
    );
    expect(pageMade(reply(["write_file", "a/index.html"], ["edit_file", "a/b.htm"]))).toBe(
      "a/index.html",
    );
    expect(pageMade(reply(["write_file", "a.html", "error"], ["read_file", "b.html"]))).toBe(null);
    expect(pageMade(reply(["browser_save", "a.html"], ["copy_file", "b.html"]))).toBe(null);
  });

  it("has an address the desktop window accepts", () => {
    const url = madeFileUrl("c1", "out/a..b é.csv");
    expect(url).toMatch(/^\/api\/chats\/c1\/made-files\?path=/);
    expect(url).not.toContain("..");
    expect(new URL(url, "http://x").searchParams.get("path")).toBe("out/a..b é.csv");
  });
});
