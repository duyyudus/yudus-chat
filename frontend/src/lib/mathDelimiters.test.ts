import { describe, expect, it } from "vitest";
import { normalizeMathDelimiters as n } from "./mathDelimiters";

describe("normalizeMathDelimiters", () => {
  it("rewrites inline and display delimiters", () => {
    expect(n("Area is \\( \\pi r^2 \\).")).toBe("Area is $\\pi r^2$.");
    expect(n("\\[\nx = 1\n\\]")).toBe("$$\nx = 1\n$$");
  });

  it("leaves code alone", () => {
    const md = "Use `\\(x\\)` or\n```tex\n\\[ y \\]\n```\nthen \\(z\\)";
    expect(n(md)).toBe("Use `\\(x\\)` or\n```tex\n\\[ y \\]\n```\nthen $z$");
  });

  it("is a no-op without delimiters", () => {
    expect(n("plain $x$ text")).toBe("plain $x$ text");
  });
});
