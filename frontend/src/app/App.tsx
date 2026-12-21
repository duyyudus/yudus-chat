import { QueryClientProvider } from "@tanstack/react-query";
import { useEffect } from "react";
import { ConfirmDialog } from "@/components/Dialog";
import { TooltipLayer } from "@/components/Tooltip";
import { ChatView } from "@/features/chat/ChatView";
import { SidePopups } from "@/features/chat/SideQuestion";
import { useChatListNews } from "@/features/chat/notify";
import { useSelection } from "@/features/chat/store";
import { SettingsView } from "@/features/settings/SettingsView";
import { Sidebar } from "@/features/sidebar/Sidebar";
import { findModel, firstModel, useModels } from "@/lib/models";
import { queryClient } from "@/lib/queryClient";
import { ShortcutsDialog } from "./ShortcutsDialog";
import { useShortcuts } from "./shortcuts";
import { useUi } from "./ui";

/** Keep a usable model selected: if the saved one is gone or offline, pick the first available. */
function useAutoSelectModel() {
  const { data } = useModels();
  const { selection, select } = useSelection();
  useEffect(() => {
    if (!data) return;
    if (findModel(data, selection?.endpointId, selection?.modelId)) return;
    // Keep a selection whose endpoint is only temporarily unreachable.
    const ep = data.find((e) => e.endpoint.id === selection?.endpointId);
    if (ep && ep.status === "offline" && data.every((e) => e.status !== "online")) return;
    const first = firstModel(data);
    select(first ? { endpointId: first.entry.endpoint.id, modelId: first.model.id } : null);
  }, [data, selection, select]);
}

function Shell() {
  const { view, sidebarOpen } = useUi();
  useAutoSelectModel();
  useShortcuts();
  useChatListNews();
  return (
    <div className="flex h-full">
      {sidebarOpen && <Sidebar />}
      {view === "settings" ? <SettingsView /> : <ChatView />}
      <SidePopups />
      <ConfirmDialog />
      <ShortcutsDialog />
      <TooltipLayer />
    </div>
  );
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <Shell />
    </QueryClientProvider>
  );
}
