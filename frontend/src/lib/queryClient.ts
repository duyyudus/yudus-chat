import { QueryClient } from "@tanstack/react-query";

/** Shared so stores outside React can refresh server data (e.g. the chat list). */
export const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false, retry: 1 } },
});

export const chatsKey = ["chats"] as const;

export const refreshChatList = () => queryClient.invalidateQueries({ queryKey: chatsKey });
