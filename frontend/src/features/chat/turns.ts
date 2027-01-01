/** The turns of a conversation (a question and its answer), as the navigation rail lists them. */

import { splitQuotes } from "@/lib/quote";
import { toPlainText } from "@/lib/plainText";
import { replyText } from "./derive";
import type { Msg } from "./store";

export interface Turn {
  user: Msg;
  reply: Msg | null;
}

export function turnsOf(path: Msg[]): Turn[] {
  const turns: Turn[] = [];
  for (const m of path) {
    if (m.role === "user") turns.push({ user: m, reply: null });
    else if (turns.length) turns[turns.length - 1]!.reply = m;
  }
  return turns;
}

const oneLine = (text: string, most: number) => text.replace(/\s+/g, " ").trim().slice(0, most);

/** What the user said, on one line: without the quotes, unless there is nothing else. */
export function turnTitle({ user }: Turn): string {
  const parts = splitQuotes(user.content);
  const said = parts.filter((p) => !p.quote);
  const text = oneLine((said.length ? said : parts).map((p) => p.text).join(" "), 200);
  return (
    text ||
    (user.skill && `/${user.skill.name}`) ||
    user.attachments.map((a) => a.name).join(", ") ||
    "Message"
  );
}

/** The start of a reply's Markdown: of its final text, or of what it wrote before its tools if it
 *  has none. Not all of it, as that takes a while to read, and so that it soon stops changing. */
export function replyStart({ reply }: Turn): string {
  return reply ? (reply.content.trim() || replyText(reply)).slice(0, 1500) : "";
}

/** What the card shows of that. */
export const previewOf = (start: string) => oneLine(toPlainText(start), 300);
