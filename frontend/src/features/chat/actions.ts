/** Chat actions shared by the sidebar, the chat header and keyboard shortcuts. */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useUi } from "@/app/ui";
import {
  deleteChats,
  getAvailableSkills,
  getChat,
  getSettings,
  listMcpServers,
  listTools,
  openChatFolder,
  putSettings,
  type ChatSummary,
  type Settings,
  updateChat,
} from "@/lib/api";
import { saveText } from "@/lib/desktop";
import { chatsKey, queryClient, toolsKey, refreshChatList } from "@/lib/queryClient";
import { pathTo } from "./tree";
import { useSide } from "./side";
import { fromServer, useChat, type Msg } from "./store";

export const settingsKey = ["settings"] as const;

export function useSettings() {
  return useQuery({ queryKey: settingsKey, queryFn: getSettings, staleTime: Infinity });
}

export async function saveSettings(patch: Partial<Settings>) {
  queryClient.setQueryData(settingsKey, await putSettings(patch));
  if (patch.tools_enabled || patch.tool_approval)
    void queryClient.invalidateQueries({ queryKey: toolsKey });
}

export { toolsKey };

export const mcpKey = ["mcp-servers"] as const;

/** The MCP servers, asked for again while one is still connecting. */
export function useMcpServers() {
  return useQuery({
    queryKey: mcpKey,
    queryFn: listMcpServers,
    refetchInterval: (q) => (q.state.data?.some((s) => s.status === "connecting") ? 1500 : false),
  });
}

/** Every tool the backend has, with whether it is available app-wide. */
export function useTools() {
  // A server's tools are only listed once it is connected, which can be after the first request:
  // ask again whenever the servers' tools change.
  const { data: servers } = useMcpServers();
  const connected = (servers ?? [])
    .filter((s) => s.status === "connected")
    .flatMap((s) => s.tools.map((t) => t.id))
    .join(" ");
  return useQuery({
    queryKey: [...toolsKey, connected],
    queryFn: listTools,
    staleTime: Infinity,
    placeholderData: keepPreviousData,
  });
}

/** The skills a chat in this folder (or none) could use. */
export const chatSkillsQuery = (workDir: string | null) => ({
  queryKey: ["chat-skills", workDir],
  queryFn: () => getAvailableSkills(workDir),
  // Skills are files: look again each time.
  staleTime: 0,
});

/** Run `action` now, or after confirming that the open temporary chat will be lost. */
export function guardLeave(action: () => void) {
  const { chat, messages, keepState } = useChat.getState();
  const settings = queryClient.getQueryData<Settings>(settingsKey);
  const ask = settings?.confirm_temp_leave ?? true;
  if (chat?.temporary && keepState === "unsure") {
    useUi.getState().askConfirm({
      title: "Leave this chat?",
      body:
        "It isn't known yet whether this chat was saved, as you asked. It isn't deleted when you " +
        "leave. If it is saved, it is in the sidebar, where you can delete it.",
      confirmLabel: "Leave",
      onConfirm: action,
    });
    return;
  }
  // One that is being kept isn't lost.
  if (!chat?.temporary || keepState || Object.keys(messages).length === 0 || !ask) {
    action();
    return;
  }
  useUi.getState().askConfirm({
    title: "Leave this temporary chat?",
    body: "This chat will be deleted. Temporary chats are never saved.",
    confirmLabel: "Delete and leave",
    danger: true,
    dontAskAgain: (checked) => {
      if (checked) void saveSettings({ confirm_temp_leave: false });
    },
    onConfirm: action,
  });
}

export function goNewChat(opts?: { temporary?: boolean }) {
  guardLeave(() => {
    useChat.getState().newChat(opts);
    useUi.getState().navigate({ view: "chat", chatId: null });
  });
}

export function goToChat(chatId: string) {
  const open = useChat.getState().chat;
  if (open?.id === chatId) {
    // A temporary chat has no address of its own: it would be gone after a reload.
    useUi.getState().navigate({ view: "chat", chatId: open.temporary ? null : chatId });
    return;
  }
  guardLeave(() => useUi.getState().navigate({ view: "chat", chatId }));
}

/** Remove chats from every cached list and close the open one if it was among them. */
export function forgetChats(ids: string[]) {
  const gone = new Set(ids);
  queryClient.setQueriesData<ChatSummary[]>({ queryKey: chatsKey }, (list) =>
    list?.filter((c) => !gone.has(c.id)),
  );
  for (const id of ids) useSide.getState().closeAll(id);
  const open = useChat.getState().chat;
  if (open && gone.has(open.id)) {
    useChat.getState().dropIfOpen(ids);
    useUi.getState().navigate({ view: "chat", chatId: null }, { replace: true });
  }
  void queryClient.invalidateQueries({ queryKey: chatsKey });
}

/** Ask, then delete. `title` names the chat when there is just one. */
export function confirmDelete(ids: string[], title?: string, onDone?: () => void) {
  if (ids.length === 0) return;
  const many = ids.length > 1;
  useUi.getState().askConfirm({
    title: many ? `Delete ${ids.length} chats?` : "Delete this chat?",
    body: many
      ? "These chats and all their replies will be deleted from this computer. This can't be undone."
      : `“${title || "Untitled"}” and all its replies will be deleted from this computer. This can't be undone.`,
    confirmLabel: many ? `Delete ${ids.length}` : "Delete",
    danger: true,
    async onConfirm() {
      const { deleted } = await deleteChats(ids);
      forgetChats(deleted);
      onDone?.();
    },
  });
}

export async function renameChat(chatId: string, title: string) {
  const name = title.trim();
  if (!name) return;
  const store = useChat.getState();
  if (store.chat?.id === chatId) {
    await store.update({ title: name });
    return;
  }
  const updated = await updateChat(chatId, { title: name });
  queryClient.setQueriesData<ChatSummary[]>({ queryKey: chatsKey }, (list) =>
    list?.map((c) => (c.id === chatId ? { ...c, title: updated.title } : c)),
  );
}

export async function pinChat(chatId: string, pinned: boolean) {
  const store = useChat.getState();
  if (store.chat?.id === chatId) await store.update({ pinned });
  else await updateChat(chatId, { pinned });
  await refreshChatList();
}

/** Show the chat's folder in the file manager; if that fails, say why and offer to try again. */
export async function openFolder(chatId: string) {
  try {
    await openChatFolder(chatId);
  } catch (e) {
    useUi.getState().askConfirm({
      title: "Couldn't open the chat's folder",
      body: e instanceof Error ? e.message : String(e),
      confirmLabel: "Try again",
      onConfirm: () => openChatFolder(chatId),
    });
  }
}

export function chatToMarkdown(title: string, path: Msg[]): string {
  const parts = [`# ${title || "Untitled"}`];
  for (const m of path) {
    const who = m.role === "user" ? "You" : (m.model ?? "Assistant");
    const files = m.attachments?.length
      ? `_Attached: ${m.attachments.map((a) => a.name).join(", ")}_`
      : "";
    parts.push(`## ${who}\n\n${[files, m.content.trim()].filter(Boolean).join("\n\n")}`);
  }
  return parts.join("\n\n") + "\n";
}

export function safeFilename(title: string): string {
  const name = title
    .replace(/[\\/:*?"<>|\p{Cc}]+/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
  return (name.slice(0, 80) || "chat") + ".md";
}

/** Download the chat's current branch as a Markdown file. */
export async function exportMarkdown(chatId: string) {
  const full = await getChat(chatId);
  const nodes: Record<string, Msg> = {};
  for (const m of full.messages) {
    const msg = fromServer(m);
    if (msg) nodes[msg.id] = msg;
  }
  const path = pathTo(nodes, full.active_leaf_id).filter(
    (m) => m.content.trim() || m.attachments.length > 0,
  );
  const md = chatToMarkdown(full.title, path);
  await saveText(safeFilename(full.title), md, "text/markdown");
}
