/** "Fork into a new chat": a new chat with this one's history up to a reply. */

import { create } from "zustand";
import { useUi } from "@/app/ui";
import { forkChat } from "@/lib/api";
import { refreshChatList } from "@/lib/queryClient";
import { goToChat } from "./actions";
import { useChat } from "./store";

interface ForkState {
  /** One at a time: copying the chat's files can take a while. */
  busy: boolean;
  /** Why the last one failed, shown under the reply it was from. */
  failed: { messageId: string; why: string } | null;
}

export const useFork = create<ForkState>()(() => ({ busy: false, failed: null }));

export async function forkFrom(chatId: string, messageId: string): Promise<void> {
  if (useFork.getState().busy) return;
  useFork.setState({ busy: true, failed: null });
  try {
    // The new chat gets the settings as the user sees them here.
    await useChat.getState().settingsSaved(chatId);
    const { id } = await forkChat(chatId, messageId);
    void refreshChatList();
    // Only if the user is still in the chat.
    const ui = useUi.getState();
    if (ui.view === "chat" && ui.chatId === chatId) goToChat(id);
  } catch (e) {
    const why = e instanceof Error ? e.message : String(e);
    useFork.setState({ failed: { messageId, why } });
  } finally {
    useFork.setState({ busy: false });
  }
}
