import { describe, expect, it } from "vitest";
import { collectSources, linkCitations } from "./citations";

const sources = collectSources([
  {
    calls: [
      {
        name: "web_search",
        meta: {
          results: [
            { n: 1, title: 'A "quoted"', url: "https://a.org/x" },
            { n: 2, title: "B", url: "https://b.org/(paren)" },
          ],
        },
      },
      { name: "fetch_page", meta: { url: "https://c.org" } },
    ],
  },
]);

describe("citations", () => {
  it("collects search results by number", () => {
    expect([...sources.keys()]).toEqual([1, 2]);
  });

  it("links known citations, in every bracket form", () => {
    expect(linkCitations("Yes [1].", sources)).toBe('Yes [1](https://a.org/x "A quoted").');
    expect(linkCitations("[1][2]", sources)).toBe(
      '[1](https://a.org/x "A quoted")[2](https://b.org/%28paren%29 "B")',
    );
    expect(linkCitations("[1, 2]", sources)).toBe(
      '[1](https://a.org/x "A quoted") [2](https://b.org/%28paren%29 "B")',
    );
  });

  it("leaves unknown numbers, links, definitions and code alone", () => {
    expect(linkCitations("[3] and [1, 3]", sources)).toBe("[3] and [1, 3]");
    expect(linkCitations("[1](https://x.org) [1]: y", sources)).toBe("[1](https://x.org) [1]: y");
    expect(linkCitations("`a[1]` and\n```\nx[1]\n```", sources)).toBe("`a[1]` and\n```\nx[1]\n```");
    expect(linkCitations("[1]", new Map())).toBe("[1]");
  });
});
