/** "Continue in a new chat": the model summarises the open chat; a new chat starts from it. */

import { create } from "zustand";
import { useUi } from "@/app/ui";
import { summarizeChat, type ChatMeta } from "@/lib/api";
import { guardLeave } from "./actions";
import { useChat, useSelection } from "./store";

interface ContinueState {
  /** The chat being summarised, while the model writes. */
  busy: string | null;
  error: string | null;
  /** For the chat it concerns. */
  errorFor: string | null;
}

export const useContinue = create<ContinueState>()(() => ({
  busy: null,
  error: null,
  errorFor: null,
}));

/** The new chat's first message, for the user to edit and send. */
export function continuationText(title: string, summary: string): string {
  const name = title ? `, “${title}”` : "";
  return `Continuing from an earlier chat${name}. Summary:\n\n${summary.trim()}\n\n`;
}

export async function continueInNewChat(chat: ChatMeta): Promise<void> {
  if (useContinue.getState().busy) return;
  useContinue.setState({ busy: chat.id, error: null, errorFor: null });
  let summary: string;
  let title: string;
  try {
    // The title from the backend: a new chat gets its first one there.
    ({ summary, title } = await summarizeChat(chat.id));
  } catch (e) {
    useContinue.setState({
      busy: null,
      error: e instanceof Error ? e.message : String(e),
      errorFor: chat.id,
    });
    return;
  }
  useContinue.setState({ busy: null });
  // The user may have moved on while the model wrote: only switch if this chat is still open.
  if (useChat.getState().chat?.id !== chat.id) return;
  guardLeave(() => {
    if (chat.endpoint_id && chat.model_id) {
      useSelection.getState().select({ endpointId: chat.endpoint_id, modelId: chat.model_id });
    }
    useChat.getState().newChat({
      temporary: chat.temporary,
      prefill: continuationText(title, summary),
      draft: {
        system_prompt: chat.system_prompt,
        params: chat.params,
        tools: chat.tools,
        skills: chat.skills,
        work_dir: chat.work_dir,
      },
    });
    useUi.getState().navigate({ view: "chat", chatId: null });
  });
}
