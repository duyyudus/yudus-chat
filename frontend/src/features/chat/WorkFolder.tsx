/**
 * "Work in folder": the folder on the computer a chat works in (`work_dir` on the backend),
 * instead of the one of its own that every saved chat has.
 * Picked in the chat's settings, or from the header before the chat starts. The desktop window
 * has a folder dialog; a browser tab can't give paths, so there the path is typed or pasted.
 */

import { useState } from "react";
import { FolderIcon } from "@/components/icons";
import { canPickFolder, pickFolder } from "@/lib/desktop";
import { folderName } from "@/lib/paths";
import { useChatStore, useThisChat, type ChatState } from "./store";
import { useTyped } from "./useTyped";

/** The open chat's folder (or the new chat's), and how to change it. */
function useWorkFolder() {
  const current = useThisChat((s) => (s.chat ? s.chat.work_dir : s.draft.work_dir) ?? null);
  const temporary = useThisChat((s) => (s.chat ? s.chat.temporary : s.temporary));
  const folderErr = useThisChat((s) => s.folderErr);
  const set = useThisChat((s) => s.setFolder);
  const store = useChatStore();
  const [failed, setFailed] = useState<string | null>(null);
  /** Pick one in a dialog. It is for the chat, and the kind of chat, that it was opened in. */
  const browse = async (from?: string) => {
    setFailed(null);
    const isTemporary = (s: ChatState) => (s.chat ? s.chat.temporary : s.temporary);
    const { place } = store.getState();
    try {
      const picked = await pickFolder(from);
      const now = store.getState();
      if (picked && now.place === place && !isTemporary(now)) set(picked);
    } catch (e) {
      setFailed(e instanceof Error ? e.message : String(e));
    }
  };
  return { current, temporary, set, browse, err: failed ?? folderErr };
}

/** The chat settings' "Working folder" section. */
export function FolderField() {
  const { current, temporary, set, browse, err } = useWorkFolder();
  const commit = (path: string) => {
    if ((path.trim() || null) !== current) set(path);
  };
  const { props, reset } = useTyped(current ?? "", commit);

  return (
    <div className="mt-4 flex flex-col gap-1.5 text-[12.5px] text-text-muted">
      <span className="flex items-center justify-between">
        <label htmlFor="work-folder">Working folder</label>
        {current && !temporary && (
          <button type="button" onClick={() => set(null)} className="text-link hover:underline">
            Use the chat's own folder
          </button>
        )}
      </span>
      {temporary ? (
        <p className="text-text-faint">Temporary chats can't work in a folder.</p>
      ) : (
        <>
          <div className="flex gap-1.5">
            <input
              id="work-folder"
              {...props}
              spellCheck={false}
              placeholder={
                canPickFolder() ? "The chat's own" : "The chat's own. Paste a folder's full path"
              }
              onKeyDown={(e) => {
                if (e.key === "Enter") e.currentTarget.blur();
                if (e.key === "Escape") reset();
              }}
              className="h-[34px] min-w-0 flex-1 rounded-lg border border-border bg-bg px-2.5 font-mono text-[12.5px] text-text outline-none placeholder:font-sans placeholder:text-text-faint focus:border-text-faint"
            />
            {canPickFolder() && (
              <button
                type="button"
                onClick={() => void browse(current ?? "")}
                className="h-[34px] shrink-0 rounded-lg border border-border px-2.5 text-text-soft hover:bg-surface-2"
              >
                Browse…
              </button>
            )}
          </div>
          <p className="text-text-faint">
            The model can read, search and change the files in it (changes ask first), and Python
            runs here.
          </p>
        </>
      )}
      {err && <p className="text-danger">{err}</p>}
    </div>
  );
}

/**
 * The header's folder button: the chat's folder, which opens the chat settings; or, on the
 * new-chat screen, "Work in folder", which asks for one.
 */
export function FolderChip({ onSettings, isNew }: { onSettings: () => void; isNew: boolean }) {
  const { current, temporary, browse, err } = useWorkFolder();
  if (temporary || (!current && !isNew)) return null;

  return (
    <button
      type="button"
      data-tip={err ?? (current ? current : "Let this chat work on the files in a folder")}
      aria-label={current ? `Working folder: ${current}` : "Work in folder"}
      onClick={() => void (current || !canPickFolder() ? onSettings() : browse())}
      className={`flex h-8 max-w-[220px] shrink-0 items-center gap-1.5 rounded-lg border px-2.5 text-[12.5px] whitespace-nowrap hover:bg-surface @max-[640px]:max-w-[130px] ${
        err ? "border-danger text-danger" : "border-border text-text-muted"
      }`}
    >
      <FolderIcon size={14} className="shrink-0" />
      {/* In a narrow header (ChatView) only the icon, which has a tooltip. */}
      <span className={`truncate ${current ? "@max-[480px]:hidden" : "@max-[640px]:hidden"}`}>
        {current ? folderName(current) : "Work in folder"}
      </span>
    </button>
  );
}
