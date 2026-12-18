import { useUi } from "@/app/ui";
import { GearIcon, PlusIcon, SidebarIcon } from "@/components/icons";
import { useChat } from "@/features/chat/store";

export function Sidebar() {
  const { toggleSidebar, setView, view } = useUi();
  const reset = useChat((s) => s.reset);

  return (
    <nav aria-label="Chats" className="flex w-[264px] shrink-0 flex-col bg-sidebar px-3 pt-3 pb-3">
      <div className="flex h-11 items-center justify-between pr-0.5 pl-2">
        <span className="font-serif text-[19px] font-semibold">Yudus Chat</span>
        <button
          type="button"
          aria-label="Close sidebar"
          onClick={toggleSidebar}
          className="flex size-9 items-center justify-center rounded-lg text-text-muted hover:bg-surface"
        >
          <SidebarIcon size={18} />
        </button>
      </div>

      <button
        type="button"
        onClick={() => {
          reset();
          setView("chat");
        }}
        className="mt-3 flex h-10 items-center gap-2.5 rounded-[10px] bg-surface px-3.5 text-[14.5px] hover:bg-surface-2"
      >
        <PlusIcon size={16} className="text-accent" />
        New chat
        <span className="ml-auto text-xs text-text-faint">Ctrl K</span>
      </button>

      <div className="flex-1 px-2 pt-6 text-[13px] text-text-faint">
        <p>This conversation isn't saved yet.</p>
        <p className="mt-1">Chat history is coming soon.</p>
      </div>

      <div className="border-t border-surface pt-2">
        <button
          type="button"
          onClick={() => setView(view === "settings" ? "chat" : "settings")}
          aria-current={view === "settings" ? "page" : undefined}
          className="flex h-9 w-full items-center gap-2.5 rounded-lg px-2 text-[14px] text-text-soft hover:bg-surface aria-[current=page]:bg-surface"
        >
          <GearIcon size={16} />
          Settings
        </button>
      </div>
    </nav>
  );
}
