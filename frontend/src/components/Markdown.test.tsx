import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FileLinkContext } from "@/features/preview/store";
import { toPlainText } from "@/lib/plainText";
import { Markdown } from "./Markdown";

const html = (md: string, streaming = false) =>
  renderToStaticMarkup(<Markdown streaming={streaming}>{md}</Markdown>);
const formulas = (md: string) => html(md).split('class="katex"').length - 1;

const MONEY = [
  "- Trading around **$210** as of mid-December (about $210.01 on Dec 17), **down ~19%** vs. $256.03.",
  "- **52-week range: $183.86 (Oct 30) to $265.94 (July 7)** — so it's ~21% below",
  "- Net bookings $1.60bn, **below its own $1.62–1.67bn guide**; net loss $54m. But it kept **$8.0–8.2bn** and jumped to ~$224.64",
  "From $5-$10, $5/$10, US$5 or $ 5 and $ 6.",
];

describe("Markdown dollars", () => {
  it.each(MONEY)("keeps money as text: %s", (md) => {
    expect(formulas(md)).toBe(0);
    expect(html(md, true)).not.toContain("katex");
    expect(html(md)).not.toContain("**");
    expect(toPlainText(md)).toBe(md.replaceAll("**", ""));
  });

  it("still renders maths", () => {
    expect(formulas("So $x$, $ y $, $2x + 1$ and the $n$-th or \\( z \\).")).toBe(5);
    expect(formulas("$$\nx = 1\n$$")).toBe(1);
    expect(formulas("It costs $5 when $x$ is 2, and $10 when $y$ is 3.")).toBe(2);
  });

  it("leaves dollars in code alone", () => {
    expect(formulas("Run `echo $A$B` for $5")).toBe(0);
    expect(html("Run `echo $A$B`")).toContain("echo $A$B");
  });
});

describe("Markdown tables", () => {
  const row = (cell: string) => html(`| A |\n|---|\n| ${cell} |`).split("<tbody")[1];

  it("lets long names wrap between their parts, in cells only", () => {
    const path = "backend/tools/web_search.py";
    const parts = "backend/<wbr/>tools/<wbr/>web_<wbr/>search.<wbr/>py";
    expect(row(path)).toContain(parts);
    expect(row(`\`${path}\``)).toContain(parts);
    expect(row(`[${path}](https://a.org)`)).toContain(parts);
    for (const mark of ["**", "*", "~~", "***"]) {
      expect(row(`${mark}${path}${mark}`)).toContain(parts);
    }
    expect(row(`**[${path}](https://a.org)**`)).toContain(parts);
    expect(html(`See \`${path}\``)).not.toContain("<wbr");
  });

  it("leaves short names and words whole", () => {
    expect(row("`src/app.ts` Organisers internationalisation")).not.toContain("<wbr");
  });
});

describe("Markdown citations", () => {
  it("keeps a table's cells when a source has a pipe in its title or address", () => {
    const sources = new Map([[3, { n: 3, title: "Bench | Analysis", url: "https://a.org/x|y" }]]);
    const table = "| | A | B |\n|---|---|---|\n| Who | One [3] | Two |";
    for (const streaming of [false, true]) {
      const out = renderToStaticMarkup(
        <Markdown sources={sources} streaming={streaming}>
          {table}
        </Markdown>,
      );
      const cells = [...out.matchAll(/<td[^>]*>(.*?)<\/td>/g)].map((m) =>
        m[1].replace(/<[^>]+>/g, ""),
      );
      expect(cells).toEqual(["Who", "One 3", "Two"]);
      expect(out).toContain('title="Bench | Analysis"');
      expect(out).toContain('href="https://a.org/x%7Cy"');
    }
  });
});

describe("Markdown file names", () => {
  it("opens a full path after the chat got another folder, but not a relative one", () => {
    const links = { open: () => {}, current: "D:/b", folder: "D:/a", moved: "In D:/a." };
    const out = (name: string) =>
      renderToStaticMarkup(
        <FileLinkContext.Provider value={links}>
          <Markdown>{`See \`${name}\``}</Markdown>
        </FileLinkContext.Provider>,
      );
    expect(out("C:\\logs\\app.log")).toContain('role="link"');
    expect(out("logs/app.log")).not.toContain('role="link"');
    expect(out("logs/app.log")).toContain('title="In D:/a."');
  });
});
