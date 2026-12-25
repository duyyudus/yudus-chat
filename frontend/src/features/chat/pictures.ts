/** Which pictures of a reply show: the model often checks one and makes it again at once. */

import type { ToolImage } from "./ToolImages";
import { isPending, type Msg, type ToolCall } from "./store";

/** A call's pictures: those to show below its card, and those a later call made again. */
export interface CallPictures {
  shown: ToolImage[];
  earlier: ToolImage[];
  /** They wait until the model has looked at them. */
  checking: boolean;
}

/** From this much text on, the model is answering, not saying that it will fix something. */
const ANSWERING = 280;

const imagesOf = (c: ToolCall) => (c.meta?.images as ToolImage[] | undefined) ?? [];

/** Numbers as the model wrote them: 3, "3" or [3]. */
const numbers = (given: unknown) => (JSON.stringify(given ?? "").match(/\d+/g) ?? []).map(Number);

/**
 * The pictures a call is meant to take the place of: those in `replaces`, and the drawing that
 * `edits` change, which is the last one (`lastDrawing`) unless the call names it.
 */
function asked(c: ToolCall, lastDrawing: number | undefined): number[] {
  const a = c.arguments as Record<string, unknown> | null;
  if (!a || typeof a !== "object") return [];
  const old = numbers(a.replaces);
  if (c.name !== "draw" || !a.edits || a.edits === "[]" || (a.edits as unknown[]).length === 0)
    return old;
  if (a.picture !== undefined && a.picture !== null) return [...old, ...numbers(a.picture)];
  return lastDrawing === undefined ? old : [...old, lastDrawing];
}

/** By call id, for calls that made pictures. */
export function picturesOf(m: Msg): Map<string, CallPictures> {
  const out = new Map<string, CallPictures>();
  const calls = m.rounds.flatMap((r) => r.calls);
  if (!calls.some((c) => imagesOf(c).length > 0)) return out;

  const working = m.status === "streaming" && m.content.trim().length < ANSWERING;
  const last = new Set(m.rounds.at(-1)?.calls.map((c) => c.id));
  // By number: the last call with it. The same drawing asked for twice comes back as it was.
  const newest = new Map<number, string>();
  const replaced = new Set<number>();
  let lastDrawing: number | undefined;
  for (const c of calls) {
    for (const i of imagesOf(c)) if (i.number !== undefined) newest.set(i.number, c.id);
    // What it really took the place of; until it is done, or if it failed and the model may
    // try once more, what it is meant to.
    const trying = working && (isPending(c) || (c.ok === false && c.status !== "skipped"));
    const old = trying ? asked(c, lastDrawing) : ((c.meta?.replaces as number[] | undefined) ?? []);
    for (const n of old) replaced.add(n);
    if (c.name === "draw")
      for (const i of imagesOf(c)) lastDrawing = Math.max(lastDrawing ?? 0, i.number ?? 0);
  }
  for (const c of calls) {
    const images = imagesOf(c);
    if (images.length === 0) continue;
    const isOld = (i: ToolImage) =>
      i.number !== undefined && (replaced.has(i.number) || newest.get(i.number) !== c.id);
    const current = images.filter((i) => !isOld(i));
    const checking = working && last.has(c.id) && !!c.meta?.checked && current.length > 0;
    out.set(c.id, { shown: checking ? [] : current, earlier: images.filter(isOld), checking });
  }
  return out;
}
