/**
 * "Work in folder": the folder on the computer a chat works in (`work_dir` on the backend),
 * instead of the one of its own that every saved chat has.
 * Picked in the chat's settings, or from the header before the chat starts. The desktop window
 * has a folder dialog; a browser tab can't give paths, so there the path is typed or pasted.
 */

import { useState } from "react";
import { FolderIcon } from "@/components/icons";
import { checkFolder } from "@/lib/api";
import { canPickFolder, pickFolder } from "@/lib/desktop";
import { folderName } from "@/lib/paths";
import { useThisChat } from "./store";

/** The open chat's folder (or the new chat's), and how to change it. */
function useWorkFolder() {
  const chat = useThisChat((s) => s.chat);
  const draft = useThisChat((s) => s.draft);
  const temporary = useThisChat((s) => (s.chat ? s.chat.temporary : s.temporary));
  const update = useThisChat((s) => s.update);
  const current = (chat ? chat.work_dir : draft.work_dir) ?? null;

  /** Use `path` (null or empty: the chat's own folder). The backend checks it and gives its full form. */
  const set = async (path: string | null) => {
    const wanted = path?.trim() || null;
    if (!wanted) return update({ work_dir: null });
    // A chat checks the path when it's saved; a draft has to ask now, or the first message fails.
    return update({ work_dir: chat ? wanted : (await checkFolder(wanted)).path });
  };
  return { current, temporary, set };
}

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** The chat settings' "Working folder" section. */
export function FolderField() {
  const { current, temporary, set } = useWorkFolder();
  const [text, setText] = useState(current ?? "");
  const [shown, setShown] = useState(current);
  const [err, setErr] = useState<string | null>(null);
  // The path refused last, so leaving the field again doesn't ask again.
  const [refused, setRefused] = useState<string | null>(null);
  if (shown !== current) {
    // Changed elsewhere (the header, another tab): show the saved value.
    setShown(current);
    setText(current ?? "");
  }

  const commit = async (path: string | null) => {
    const wanted = path?.trim() || null;
    if (wanted === current || (wanted !== null && wanted === refused)) return;
    setErr(null);
    setRefused(null);
    try {
      await set(path);
    } catch (e) {
      setErr(message(e));
      setRefused(wanted);
    }
  };

  const browse = async () => {
    setErr(null);
    try {
      const picked = await pickFolder(current ?? "");
      if (picked) await commit(picked);
    } catch (e) {
      setErr(message(e));
    }
  };

  return (
    <div className="mt-4 flex flex-col gap-1.5 text-[12.5px] text-text-muted">
      <span className="flex items-center justify-between">
        <label htmlFor="work-folder">Working folder</label>
        {current && !temporary && (
          <button
            type="button"
            onClick={() => void commit(null)}
            className="text-link hover:underline"
          >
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
              value={text}
              spellCheck={false}
              placeholder={
                canPickFolder() ? "The chat's own" : "The chat's own. Paste a folder's full path"
              }
              onChange={(e) => setText(e.target.value)}
              onBlur={() => void commit(text)}
              onKeyDown={(e) => {
                if (e.key === "Enter") e.currentTarget.blur();
                if (e.key === "Escape") setText(current ?? "");
              }}
              className="h-[34px] min-w-0 flex-1 rounded-lg border border-border bg-bg px-2.5 font-mono text-[12.5px] text-text outline-none placeholder:font-sans placeholder:text-text-faint focus:border-text-faint"
            />
            {canPickFolder() && (
              <button
                type="button"
                onClick={() => void browse()}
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
  const { current, temporary, set } = useWorkFolder();
  const [err, setErr] = useState<string | null>(null);
  if (temporary || (!current && !isNew)) return null;

  const ask = async () => {
    if (!canPickFolder()) {
      onSettings();
      return;
    }
    setErr(null);
    try {
      const picked = await pickFolder();
      if (picked) await set(picked);
    } catch (e) {
      setErr(message(e));
    }
  };

  return (
    <button
      type="button"
      data-tip={err ?? (current ? current : "Let this chat work on the files in a folder")}
      aria-label={current ? `Working folder: ${current}` : "Work in folder"}
      onClick={() => void (current ? onSettings() : ask())}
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
