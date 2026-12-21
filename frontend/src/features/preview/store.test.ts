import { describe, expect, it } from "vitest";
import { languageOf, looksLikeFile, rankFiles } from "./store";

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
});

describe("languageOf", () => {
  it("spells out a few extensions", () => {
    expect(languageOf("a/b.py")).toBe("python");
    expect(languageOf("x.json")).toBe("json");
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
