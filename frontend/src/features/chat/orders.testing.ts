/** For tests that play many orders of events (permissions.test.ts, delivery.test.ts). */

import { vi } from "vitest";

/** Numbers from 0 to 1 that are the same for the same seed. */
export function random(seed: number) {
  let a = seed * 0x9e3779b9;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 2 ** 32;
  };
}

const channel = new MessageChannel();
/** A turn of the event loop, by something the fake timers leave alone. */
const turn = () =>
  new Promise<void>((r) => {
    channel.port1.onmessage = () => r();
    channel.port2.postMessage(0);
  });

/** Let everything that doesn't wait for a timer happen. */
export async function calm() {
  for (let i = 0; i < 4; i++) {
    await vi.advanceTimersByTimeAsync(20);
    await turn();
  }
}

/** Play them all. If any fail: which, by kind, and the shortest of each. */
export async function playAll(
  { from, many }: { from: number; many: number },
  play: (seed: number) => Promise<string[]>,
): Promise<Set<string>> {
  const seen = new Set<string>();
  const failed = new Map<string, { n: number; shortest: string }>();
  for (let seed = from; seed < from + many; seed++) {
    try {
      for (const step of await play(seed)) seen.add(step);
    } catch (e) {
      const why = e instanceof Error ? e.message : String(e);
      const kind = why.split(", order ")[0]!.replace(/\bm\d+\b/, "a message");
      const { n = 0, shortest = why } = failed.get(kind) ?? {};
      await vi.advanceTimersByTimeAsync(600_000); // so that the next one begins anew
      failed.set(kind, { n: n + 1, shortest: why.length < shortest.length ? why : shortest });
    }
  }
  if (failed.size) {
    const all = [...failed].map(([kind, f]) => `${f.n} times: ${kind}\n${f.shortest}`);
    throw new Error(`Some orders fail.\n${all.join("\n\n")}`);
  }
  return seen;
}

/** Which orders to play: VITE_ORDERS of them, from VITE_ORDERS_FROM on. */
export function orders(usual: number) {
  const env = import.meta.env as Record<string, string | undefined>;
  return { from: Number(env.VITE_ORDERS_FROM ?? 1), many: Number(env.VITE_ORDERS ?? usual) };
}
