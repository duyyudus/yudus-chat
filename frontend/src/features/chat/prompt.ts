import type { PromptMessage } from "@/lib/api";

const ROLES: Record<string, string> = {
  system: "System",
  user: "User",
  assistant: "Assistant",
  tool: "Tool result",
};

/** What each message is called. A result has its tool's name: that of the latest call with its id,
 *  as models use the same ids again in later rounds. */
export function promptTitles(messages: PromptMessage[]): string[] {
  const tools = new Map<string, string>();
  return messages.map((m) => {
    for (const c of m.tool_calls ?? []) tools.set(c.id, c.function.name);
    const role = ROLES[m.role] ?? m.role;
    const tool = m.tool_call_id && tools.get(m.tool_call_id);
    return tool ? `${role}: ${tool}` : role;
  });
}

/** All that a message of a request says to the model, as text. */
export function promptText(m: PromptMessage): string {
  const content =
    typeof m.content === "string"
      ? [m.content]
      : (m.content ?? []).map((p) => p.text ?? p.image_url?.url ?? JSON.stringify(p));
  return [
    m.reasoning_content && `[Thinking]\n${m.reasoning_content}`,
    ...content,
    ...(m.tool_calls ?? []).map((c) => `[Calls ${c.function.name}]\n${c.function.arguments}`),
  ]
    .filter(Boolean)
    .join("\n\n");
}
