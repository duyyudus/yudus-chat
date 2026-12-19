import type { ChatSummary } from "@/lib/api";

export interface ChatGroup {
  label: string;
  chats: ChatSummary[];
}

const DAY = 24 * 60 * 60 * 1000;

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** Pinned (listed first by the backend), then Today / Yesterday / Previous 7 days / Previous 30 days / Month Year, by last activity. */
export function groupChats(chats: ChatSummary[], now = new Date()): ChatGroup[] {
  const today = startOfDay(now);
  const groups: ChatGroup[] = [];
  const add = (label: string, chat: ChatSummary) => {
    const last = groups[groups.length - 1];
    if (last?.label === label) last.chats.push(chat);
    else groups.push({ label, chats: [chat] });
  };
  for (const chat of chats) {
    const t = new Date(chat.updated_at);
    const day = startOfDay(t);
    let label: string;
    if (chat.pinned) label = "Pinned";
    else if (day >= today) label = "Today";
    else if (day >= today - DAY) label = "Yesterday";
    else if (day >= today - 7 * DAY) label = "Previous 7 days";
    else if (day >= today - 30 * DAY) label = "Previous 30 days";
    else label = t.toLocaleDateString(undefined, { month: "long", year: "numeric" });
    add(label, chat);
  }
  return groups;
}
