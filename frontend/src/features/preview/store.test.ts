import { describe, expect, it } from "vitest";
import { languageOf, looksLikeFile } from "./store";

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
