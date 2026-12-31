/**
 * The page a widget runs in (`widget` tool). The model wrote it, and it runs without a click, so it
 * must reach neither the app nor the internet: it could send away what the chat says.
 *
 * There are two frames. The outer one is ours and holds the policy; the inner one has the model's
 * page. Frames made with `srcdoc` take over the policy around them, so the page can't loosen it.
 * And a page may always send its own frame to another address, which only the policy of the frame
 * around it (`frame-src`) prevents.
 */

import type { ToolCall } from "./store";
import { arg } from "./toolCard";

export const POLICY = [
  "default-src 'none'", // also for frames, requests and workers
  "script-src 'unsafe-inline' 'unsafe-eval'",
  "style-src 'unsafe-inline'",
  "img-src data: blob:",
  "media-src data: blob:",
  "font-src data:",
  "form-action 'none'",
  "base-uri 'none'",
].join("; ");

/** Scripts run, with an origin of their own. Forms are for their submit event: none is sent. */
export const WIDGET_SANDBOX = "allow-scripts allow-forms";

export const MIN_HEIGHT = 48;
export const MAX_HEIGHT = 1200;

/** The app's colors, by the names the model is told (tools/widget.py). */
const COLORS = {
  bg: "card",
  surface: "surface-2",
  border: "border",
  text: "text",
  muted: "text-muted",
  accent: "accent",
  "on-accent": "on-accent",
  good: "online",
  warn: "warn",
  bad: "danger",
  c1: "part-system",
  c2: "part-tools",
  c3: "part-replies",
  c4: "part-messages",
  c5: "part-summary",
  c6: "part-tool-calls",
};

export interface WidgetTheme {
  scheme: "dark" | "light";
  colors: Record<string, string>;
}

export function currentTheme(root: HTMLElement = document.documentElement): WidgetTheme {
  const style = getComputedStyle(root);
  const colors = Object.entries(COLORS).map(([name, token]) => [
    `--${name}`,
    style.getPropertyValue(`--color-${token}`).trim(),
  ]);
  // Only where the accent itself is too pale (styles/index.css).
  const control = style.getPropertyValue("--color-control").trim();
  colors.push(["--control", control || style.getPropertyValue("--color-accent").trim()]);
  return {
    scheme: root.dataset.theme === "light" ? "light" : "dark",
    colors: Object.fromEntries(colors) as Record<string, string>,
  };
}

// `:where` counts for nothing, so any rule of the page wins.
const BASE = `
:where(html) { color-scheme: var(--scheme); background: var(--bg); }
:where(body) { margin: 0; padding: 16px; color: var(--text);
  font: 14px/1.55 Inter, ui-sans-serif, system-ui, "Segoe UI", sans-serif; }
:where(*, ::before, ::after) { box-sizing: border-box; }
:where(h1, h2, h3, h4) { margin: 0 0 8px; font-size: 15px; font-weight: 600; }
:where(p) { margin: 0 0 10px; }
:where(svg, canvas, img) { max-width: 100%; }
:where(button, select, textarea, input:not([type="range"], [type="checkbox"], [type="radio"], [type="color"])) {
  padding: 5px 10px; border: 1px solid var(--border); border-radius: 8px;
  background: var(--surface); color: var(--text); font: inherit; }
:where(button) { cursor: pointer; }
:where(button:hover) { border-color: var(--muted); }
:where(button:disabled) { opacity: 0.5; cursor: default; }
:where(input) { accent-color: var(--control); }
::selection { background-color: color-mix(in srgb, var(--accent) 30%, transparent); }
::-webkit-scrollbar { width: 12px; height: 12px; }
::-webkit-scrollbar-track, ::-webkit-scrollbar-corner { background: transparent; }
::-webkit-scrollbar-thumb { border: 3px solid transparent; border-radius: 9999px;
  background: color-mix(in srgb, var(--muted) 45%, transparent) padding-box; }
::-webkit-scrollbar-thumb:hover, ::-webkit-scrollbar-thumb:active { background-color: var(--muted); }
:where(:focus-visible) { outline: 2px solid var(--control); outline-offset: 2px; }
:where(table) { border-collapse: collapse; }
:where(th, td) { padding: 5px 10px; border-bottom: 1px solid var(--border); text-align: left; }
`;

/**
 * Runs before the page's own scripts. It says how tall the page is and what went wrong, and takes
 * new colors. The app is two frames up.
 */
const HELPER = `(() => {
  const app = parent.parent;
  const say = (kind, value) => app.postMessage({ widget: kind, value }, "*");
  addEventListener("error", (e) => {
    if (!/ResizeObserver loop/.test(e.message)) say("error", String(e.message));
  });
  addEventListener("unhandledrejection", (e) => say("error", String(e.reason)));
  addEventListener("securitypolicyviolation", (e) => {
    if (e.effectiveDirective === "form-action") return; // Enter in a form: nothing is to happen
    say("error", "It tried to load " + (e.blockedURI || "something") + ", and widgets have no internet access.");
  });
  addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented) say("escape");
  });
  addEventListener("message", (e) => {
    if (e.source !== app || !e.data || !e.data.colors) return;
    const style = document.documentElement.style;
    for (const [k, v] of Object.entries(e.data.colors)) style.setProperty(k, v);
    style.setProperty("--scheme", e.data.scheme);
    dispatchEvent(new Event("themechange"));
  });
  // Without a click in it, it may not take the keyboard from the message box.
  const focus = HTMLElement.prototype.focus;
  HTMLElement.prototype.focus = function (...a) {
    if (navigator.userActivation?.hasBeenActive ?? true) focus.apply(this, a);
  };
  // The policy doesn't cover these connections.
  for (const k of ["RTCPeerConnection", "webkitRTCPeerConnection", "WebTransport"]) delete window[k];
  addEventListener("DOMContentLoaded", () => {
    const root = document.documentElement, body = document.body;
    const size = () => Math.ceil(Math.max(root.getBoundingClientRect().height, body.scrollHeight));
    // A page with 100vh in it is taller than its frame by the same bit however tall that is, and
    // would grow for ever. A page that just grows steadily looks the same for a few frames. So
    // when that is seen, it waits until nothing moves and grows one step: if the page is taller
    // again by that bit, it only follows its frame, and from then on that bit doesn't count.
    let told = 0, width = innerWidth, height = innerHeight;
    let steps = 0, bit = 0, trying = false, timer = 0, loop = NaN;
    const tell = (h) => {
      told = h;
      say("height", h);
    };
    const measure = () => {
      clearTimeout(timer);
      const h = size(), over = h - innerHeight;
      const follows = innerWidth === width && innerHeight > height && h > told;
      if (innerWidth !== width || innerHeight !== height) {
        steps = !follows ? 0 : over === bit ? steps + 1 : 1;
        bit = over;
        if (trying && follows) loop = over;
        trying = false;
      }
      width = innerWidth;
      height = innerHeight;
      if (over === loop) return;
      if (steps < 3) return tell(h);
      timer = setTimeout(() => {
        steps = 0;
        trying = true;
        tell(size());
        timer = setTimeout(() => (trying = false), 500);
      }, 200);
    };
    // Back from the large view: once it has the size it had in the reply, which the app names,
    // that is what it goes on from. What it said meanwhile wasn't used.
    let back = 0;
    const settle = () => {
      if (!back || Math.abs(innerHeight - back) > 1) return;
      told = back;
      back = 0;
      measure();
    };
    addEventListener("resize", settle);
    addEventListener("message", (e) => {
      if (e.source !== app || !e.data || e.data.widget !== "measure") return;
      back = e.data.height;
      settle();
    });
    const watch = new ResizeObserver(measure);
    watch.observe(root);
    watch.observe(body);
    measure();
  });
})();`;

const escapeText = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");
const escapeAttribute = (s: string) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;");

function page(html: string, theme: WidgetTheme, head: string): string {
  const colors = Object.entries(theme.colors).map(([k, v]) => `${k}: ${v};`);
  return (
    `<!doctype html><html><head><meta charset="utf-8">${head}` +
    `<style>:root { --scheme: ${theme.scheme}; ${colors.join(" ")} }${BASE}</style>` +
    // A page that is a whole document is fine too: the parser takes its tags as part of this one.
    `</head><body>${html}\n</body></html>`
  );
}

/** What goes into the outer frame. */
export function framePage(html: string, theme: WidgetTheme): string {
  const inner = page(html, theme, `<script>${HELPER}</script>`);
  return (
    `<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="${POLICY}">` +
    `<style>body { margin: 0 } iframe { display: block; width: 100%; height: 100vh; border: 0 }</style>` +
    `</head><body><iframe title="Widget" sandbox="${WIDGET_SANDBOX}" ` +
    `srcdoc="${escapeAttribute(inner)}"></iframe></body></html>`
  );
}

/**
 * The widget as a file of its own. The policy still keeps it from loading anything. But there is no
 * frame around it, so a page opened this way could go to another address, as any saved page can.
 */
export function savedPage(html: string, title: string, theme: WidgetTheme): string {
  return page(
    html,
    theme,
    `<meta http-equiv="Content-Security-Policy" content="${POLICY}">` +
      `<meta name="viewport" content="width=device-width"><title>${escapeText(title)}</title>`,
  );
}

export function fileName(title: string): string {
  const name = title
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, "-")
    .replace(/^-+|-+$/g, "");
  return `${name.slice(0, 60) || "widget"}.html`;
}

export type WidgetMessage =
  { kind: "height"; height: number } | { kind: "error"; text: string } | { kind: "escape" };

/** What a widget's frame said. The model's page can send this too, so nothing in it is trusted. */
export function readMessage(data: unknown): WidgetMessage | null {
  if (!data || typeof data !== "object") return null;
  const { widget, value } = data as { widget?: unknown; value?: unknown };
  if (widget === "escape") return { kind: "escape" };
  if (widget === "error" && typeof value === "string") {
    return { kind: "error", text: value.slice(0, 300) };
  }
  if (widget === "height" && typeof value === "number" && Number.isFinite(value)) {
    return { kind: "height", height: Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, value)) };
  }
  return null;
}

/**
 * Of a reply's calls, those whose widgets show. One made again under the same title takes the place
 * of the one before: the model found a mistake in it. One that comes again as it was, also after
 * another version, is the first of them, which is loaded already.
 */
export function widgetsOf(calls: ToolCall[]): ToolCall[] {
  const made = calls.filter(
    (c) => c.name === "widget" && c.status === "done" && c.ok !== false && !!c.arguments,
  );
  const versions = new Map<string, ToolCall[]>();
  for (const c of made) {
    const title = arg(c, "title").trim().toLowerCase();
    const key = title ? `title ${title}` : `page ${arg(c, "html")}`;
    versions.set(key, [...(versions.get(key) ?? []), c]);
  }
  const shown = [...versions.values()].map((same) => {
    const last = arg(same.at(-1)!, "html");
    return same.find((c) => arg(c, "html") === last)!;
  });
  return made.filter((c) => shown.includes(c));
}
