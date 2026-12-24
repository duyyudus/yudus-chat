/**
 * Quick open: any file of the chat's folder, found by typing part of its name, opens in the
 * preview pane. Ctrl+P, the eye button in the header, or the pane's own "Open a file" button.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { PageIcon, SearchIcon } from "@/components/icons";
import { getFolderFiles, rankFiles, usePreview } from "./store";

/** `folder`: the one the chat works in, "" for its own. */
export function FilePicker({ chatId, folder }: { chatId: string | null; folder: string }) {
  const picker = usePreview((s) => s.picker);
  if (!chatId || picker !== chatId) return null;
  return <Picker chatId={chatId} folder={folder} />;
}

function Picker({ chatId, folder }: { chatId: string; folder: string }) {
  const { setPicker, show } = usePreview();
  const close = () => setPicker(null);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const { data, error, isLoading } = useQuery({
    queryKey: ["folder-files", chatId, folder],
    queryFn: () => getFolderFiles(chatId, folder),
    // Asked again each time the picker opens: the model may have made files since.
    staleTime: 0,
    retry: false,
  });
  const matches = useMemo(() => rankFiles(data?.files ?? [], query), [data, query]);

  useEffect(() => {
    list.current?.querySelector(`[data-index="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const open = (path: string | undefined) => {
    if (!path) return;
    show(chatId, path, folder);
    close();
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((i) => Math.min(i + 1, matches.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      open(matches[active]);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close();
    }
  };

  let note: string | null = null;
  if (isLoading) note = "Loading the folder's files…";
  else if (error) note = error instanceof Error ? error.message : String(error);
  else if (data && data.files.length === 0) note = "The folder has no files.";
  else if (matches.length === 0) note = "No file matches.";

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/40 p-4 pt-[12vh]"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Open a file in the preview"
        className="flex max-h-[70vh] w-[560px] max-w-full flex-col overflow-hidden rounded-2xl border border-border bg-surface shadow-[0_24px_64px_rgba(0,0,0,0.5)]"
      >
        <label className="flex items-center gap-2.5 border-b border-surface-2 px-4">
          <SearchIcon size={16} className="shrink-0 text-text-muted" />
          <input
            autoFocus
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            onKeyDown={onKey}
            placeholder="Open a file in the preview…"
            aria-label="File name"
            role="combobox"
            aria-expanded="true"
            aria-controls="file-picker-list"
            aria-activedescendant={matches.length ? `file-picker-${active}` : undefined}
            className="h-12 min-w-0 flex-1 bg-transparent text-[14px] text-text outline-none placeholder:text-text-faint"
          />
        </label>
        {note ? (
          <p className="px-4 py-5 text-[13px] text-text-muted">{note}</p>
        ) : (
          <ul
            ref={list}
            id="file-picker-list"
            role="listbox"
            className="min-h-0 flex-1 overflow-y-auto py-1.5"
          >
            {matches.map((path, i) => {
              const slash = path.lastIndexOf("/");
              return (
                <li
                  key={path}
                  id={`file-picker-${i}`}
                  data-index={i}
                  role="option"
                  aria-selected={i === active}
                  onMouseMove={() => setActive(i)}
                  onClick={() => open(path)}
                  className="mx-1.5 flex cursor-pointer items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-[13px] aria-selected:bg-surface-2"
                >
                  <PageIcon size={14} className="shrink-0 text-text-faint" />
                  <span className="shrink-0 text-text">{path.slice(slash + 1)}</span>
                  {slash > 0 && (
                    <span className="min-w-0 truncate text-[12px] text-text-faint">
                      {path.slice(0, slash)}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {data?.truncated && (
          <p className="border-t border-surface-2 px-4 py-2 text-[11.5px] text-text-faint">
            Only the first {data.files.length.toLocaleString()} files are offered.
          </p>
        )}
      </div>
    </div>
  );
}
