import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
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
