import { QueryClient } from "@tanstack/react-query";

/** Shared so stores outside React can refresh server data (e.g. the chat list). */
// The backend is on this computer (or near), so it is asked without the internet too.
export const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false, retry: 1, networkMode: "always" } },
});

export const chatsKey = ["chats"] as const;
export const toolsKey = ["tools"] as const;

export const refreshChatList = () => queryClient.invalidateQueries({ queryKey: chatsKey });
