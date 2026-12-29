import { afterEach, describe, expect, it, vi } from "vitest";
import { NoAnswer } from "@/lib/within";
import {
  checkFile,
  decodeText,
  getText,
  languageOf,
  looksLikeFile,
  rankFiles,
  typedPath,
  usePreview,
} from "./store";

describe("looksLikeFile", () => {
  it("takes file names and paths", () => {
    for (const t of ["index.html", "site/style.css", "docs\\notes.md", "chart.png", "demo.py"]) {
      expect(looksLikeFile(t)).toBe(true);
    }
  });

  it("leaves code, addresses and odd extensions alone", () => {
    for (const t of ["print(x)", "a b.py", "https://x.org/a.html", "is_empty()", "x.exe", ""]) {
      expect(looksLikeFile(t)).toBe(false);
    }
  });

  it("takes full paths, but none on a server", () => {
    expect(looksLikeFile("C:\\logs\\app.log")).toBe(true);
    expect(looksLikeFile("/etc/app.ini")).toBe(true);
    expect(looksLikeFile("\\\\host\\share\\a.txt")).toBe(false);
    expect(looksLikeFile("//host/share/a.txt")).toBe(false);
  });
});

describe("languageOf", () => {
  it("spells out a few extensions", () => {
    expect(languageOf("a/b.py")).toBe("python");
    expect(languageOf("x.json")).toBe("json");
  });
});

describe("files outside the folder", () => {
  it("knows a full path, also with quotes around it", () => {
    expect(typedPath(' "C:\\My Docs\\a.txt" ')).toBe("C:\\My Docs\\a.txt");
    expect(typedPath("C:\\bob'")).toBe("C:\\bob'");
    expect(typedPath("~/notes")).toBe("~/notes");
    expect(typedPath("/etc/hosts")).toBe("/etc/hosts");
    for (const t of ["", "/", "a.txt", "site/a.txt", "c:"]) expect(typedPath(t)).toBeNull();
  });

  it("doesn't tie a full path to the chat's folder", () => {
    usePreview.getState().show("c", "C:/x/a.txt", "D:/work");
    expect(usePreview.getState().target?.folder).toBeUndefined();
    usePreview.getState().show("c", "a.txt", "D:/work");
    expect(usePreview.getState().target?.folder).toBe("D:/work");
    usePreview.getState().close();
  });

  it("has no language for a file without an extension", () => {
    expect(languageOf("C:/my.dir/LICENSE")).toBe("text");
  });
});

describe("decodeText", () => {
  it("reads UTF-8, UTF-16 and the old Western encoding", () => {
    const read = (...bytes: number[]) => decodeText(new Uint8Array(bytes));
    expect(read(0xef, 0xbb, 0xbf, 0xc3, 0xa9)).toBe("é");
    expect(read(0xff, 0xfe, 0xe9, 0)).toBe("é");
    expect(read(0xfe, 0xff, 0, 0xe9)).toBe("é");
    expect(read(0x61, 0xe9)).toBe("aé");
  });
});

describe("rankFiles", () => {
  const files = [
    "README.md",
    "docs/index.md",
    "site/index.html",
    "site/css/style.css",
    "src/app/index.ts",
    "tests/test_index.py",
  ];

  it("keeps the folder's order with no query", () => {
    expect(rankFiles(files, "", 3)).toEqual(files.slice(0, 3));
  });

  it("puts names that start with the query first", () => {
    expect(rankFiles(files, "index")).toEqual([
      "docs/index.md",
      "site/index.html",
      "src/app/index.ts",
      "tests/test_index.py",
    ]);
  });

  it("takes folders, several words and letters in order", () => {
    expect(rankFiles(files, "site")).toEqual(["site/index.html", "site/css/style.css"]);
    expect(rankFiles(files, "site css")).toEqual(["site/css/style.css"]);
    expect(rankFiles(files, "idxh")).toEqual(["site/index.html"]);
    expect(rankFiles(files, "site\\index")[0]).toBe("site/index.html");
    expect(rankFiles(files, "zzz")).toEqual([]);
  });
});

describe("checkFile", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });
  const says = (status: number, body: object) =>
    vi.stubGlobal("fetch", () => Promise.resolve(Response.json(body, { status })));

  it("takes a clear no as an answer", async () => {
    says(404, { detail: "a isn't here" });
    expect(await checkFile("c", "a")).toEqual({ info: null, refused: "a isn't here", gone: true });
    says(409, { detail: "In b" });
    expect(await checkFile("c", "a", "")).toEqual({ info: null, refused: "In b", gone: false });
    says(200, { path: "a" });
    expect(await checkFile("c", "a")).toEqual({ info: { path: "a" } });
  });

  it("fails if nobody knows", async () => {
    says(503, { detail: "Busy" });
    await expect(checkFile("c", "a")).rejects.toThrow("Busy");
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
    await expect(checkFile("c", "a")).rejects.toThrow("Failed to fetch");
  });

  it("gives up a request that hangs", async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    vi.stubGlobal("fetch", (_: string, init: RequestInit) => {
      signals.push(init.signal!);
      return new Promise(() => {});
    });
    const info = { path: "a", url: "/preview/c/k/a", kind: "text" as const, size: 1, version: "1" };
    const all = [checkFile("c", "a"), getText(info)].map((p) => p.catch((e: unknown) => e));
    await vi.advanceTimersByTimeAsync(20_000);
    for (const p of all) expect(await p).toBeInstanceOf(NoAnswer);
    expect(signals.map((s) => s.aborted)).toEqual([true, true]);
  });
});
