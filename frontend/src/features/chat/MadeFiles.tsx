import { useState } from "react";
import { DownloadIcon, EyeIcon, PageIcon } from "@/components/icons";
import { useFileLink } from "@/features/preview/store";
import { ApiError, madeFile, madeFileUrl } from "@/lib/api";
import { saveUrl } from "@/lib/desktop";
import { formatBytes } from "@/lib/files";
import { madeBy } from "./derive";
import { useThisChat, type ToolCall } from "./store";

/** Files that calls made in the chat's own folder, each with buttons to open and download it. */
export function MadeFiles({ calls }: { calls: ToolCall[] }) {
  const chatId = useThisChat((s) => s.chat?.id);
  const isOwn = useThisChat((s) => !!s.chat && !s.chat.temporary && !s.chat.work_dir);
  const links = useFileLink();
  // By the folder of the reply, not the one the chat works in now.
  const own = links?.folder === undefined ? isOwn : links.folder === "";
  const files = madeBy(calls, own);
  const [error, setError] = useState<string | null>(null);
  if (!chatId || files.length === 0) return null;

  const download = async (path: string) => {
    setError(null);
    const name = path.split("/").pop()!;
    try {
      await saveUrl(name, madeFileUrl(chatId, path), () => madeFile(chatId, path));
    } catch (e) {
      setError(e instanceof ApiError ? `${name}: ${e.message}` : `${name} couldn't be saved`);
    }
  };

  return (
    <div className="flex flex-col items-start gap-2">
      <ul aria-label="Files made" className="flex max-w-full flex-wrap gap-2">
        {files.map((f) => (
          <li
            key={f.path}
            className="flex max-w-full items-center gap-2 rounded-xl border border-border bg-card py-1.5 pr-1.5 pl-3 text-[13px]"
          >
            <PageIcon size={16} className="shrink-0 text-accent" />
            <span className="min-w-0 truncate text-text" title={f.path}>
              {f.path}
            </span>
            {f.bytes !== undefined && (
              <span className="shrink-0 text-[11.5px] text-text-faint">{formatBytes(f.bytes)}</span>
            )}
            {own && links && !links.moved && (
              <button
                type="button"
                aria-label={`Open ${f.path}`}
                onClick={() => links.open(f.path)}
                className="flex h-7 shrink-0 items-center gap-1.5 rounded-lg px-2 text-[12.5px] text-text-soft hover:bg-surface-2 hover:text-text"
              >
                <EyeIcon size={14} />
                Open
              </button>
            )}
            <button
              type="button"
              aria-label={`Download ${f.path}`}
              onClick={() => void download(f.path)}
              className="flex h-7 shrink-0 items-center gap-1.5 rounded-lg px-2 text-[12.5px] text-text-soft hover:bg-surface-2 hover:text-text"
            >
              <DownloadIcon size={14} />
              Download
            </button>
          </li>
        ))}
      </ul>
      {error && (
        <p role="alert" className="text-[12.5px] text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
