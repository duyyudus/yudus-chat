import { describe, expect, it } from "vitest";
import type { ToolCall } from "./store";
import {
  fileName,
  framePage,
  MAX_HEIGHT,
  MIN_HEIGHT,
  readMessage,
  savedPage,
  widgetsOf,
  type WidgetTheme,
} from "./widgetPage";

const theme: WidgetTheme = { scheme: "dark", colors: { "--bg": "#111", "--text": "#eee" } };

describe("the page of a widget", () => {
  it("keeps the model's page inside the inner frame's attribute", () => {
    const html = `<p title="a">&quot; onload="x"</p></iframe><script>"</script>`;
    const out = framePage(html, theme);
    const inner = out.slice(out.indexOf('srcdoc="') + 8, out.lastIndexOf('"></iframe>'));
    expect(inner).not.toContain('"');
    const back = inner.replace(/&quot;/g, '"').replace(/&amp;/g, "&");
    expect(back).toContain(html);
    // The policy comes before the frame it is for.
    expect(out.indexOf("Content-Security-Policy")).toBeLessThan(out.indexOf("<iframe"));
  });

  it("saves under the same policy, with the title as text", () => {
    const out = savedPage("<p>Hi</p>", "a </title><script>", theme);
    expect(out).toContain("<title>a &lt;/title>&lt;script></title>");
    expect(out).toContain("default-src 'none'");
    expect(out).not.toContain("postMessage");
  });

  it("names the file after the title", () => {
    expect(fileName("Lãi kép: 5% / năm")).toBe("lãi-kép-5-năm.html");
    expect(fileName("../..")).toBe("widget.html");
  });
});

describe("what a widget says", () => {
  it("is only taken if it makes sense", () => {
    expect(readMessage({ widget: "height", value: 300 })).toEqual({ kind: "height", height: 300 });
    expect(readMessage({ widget: "height", value: 1e9 })).toMatchObject({ height: MAX_HEIGHT });
    expect(readMessage({ widget: "height", value: -5 })).toMatchObject({ height: MIN_HEIGHT });
    expect(readMessage({ widget: "error", value: "x".repeat(999) })).toMatchObject({
      text: "x".repeat(300),
    });
    for (const bad of [null, "height", {}, { widget: "height", value: NaN }, { widget: "error" }]) {
      expect(readMessage(bad)).toBeNull();
    }
  });
});

it("shows widgets that worked, each once", () => {
  const call = (id: string, more: Partial<ToolCall> = {}) =>
    ({
      id,
      name: "widget",
      status: "done",
      ok: true,
      arguments: { html: "<p>" },
      ...more,
    }) as ToolCall;
  const calls = [
    call("a"),
    call("b", { cached: true }),
    call("c", { status: "error", ok: false }),
    call("d", { status: "running" }),
    call("e", { name: "draw" }),
  ];
  expect(widgetsOf(calls).map((c) => c.id)).toEqual(["a"]);

  // Back to the first version: that one, which is loaded already.
  const version = (id: string, html: string, more: Partial<ToolCall> = {}) =>
    call(id, { arguments: { html, title: "Loan" }, ...more });
  const back = [version("a", "1"), version("b", "2"), version("c", "1", { cached: true })];
  expect(widgetsOf(back).map((c) => c.id)).toEqual(["a"]);
  expect(widgetsOf(back.slice(0, 2)).map((c) => c.id)).toEqual(["b"]);

  // Made again under its title; a failed try takes no one's place, nor does one without a title.
  const named = (id: string, title: string, more: Partial<ToolCall> = {}) =>
    call(id, { arguments: { html: "<p>", title }, ...more });
  const again = [
    named("a", "Loan"),
    named("b", "Tax"),
    named("c", " loan", { arguments: { html: "<b>", title: " loan" } }),
    named("d", "Tax", { status: "error", ok: false }),
    named("e", "", { arguments: { html: "<b>" } }),
    named("f", ""),
  ];
  expect(widgetsOf(again).map((c) => c.id)).toEqual(["b", "c", "e", "f"]);
});
