/** What the cards of tool calls share: their looks, and reading an argument. */

import type { ToolCall } from "./store";

export const card = "overflow-hidden rounded-xl border border-surface-2 bg-card text-[13.5px]";
export const row = "flex w-full items-center gap-2.5 px-3.5 py-2.5 text-left";
export const smallLabel = "mb-1 text-[11.5px] tracking-wide text-text-faint uppercase";

export function arg(call: ToolCall, key: string): string {
  const a = call.arguments;
  if (a && typeof a === "object" && key in a) {
    const v = (a as Record<string, unknown>)[key];
    return typeof v === "string" ? v : JSON.stringify(v);
  }
  return "";
}
