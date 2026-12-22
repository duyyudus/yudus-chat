import { useState } from "react";
import { DownloadIcon, PageIcon } from "@/components/icons";
import { ApiError, madeFile, madeFileUrl } from "@/lib/api";
import { saveUrl } from "@/lib/desktop";
import { formatBytes } from "@/lib/files";
import type { MadeFile } from "./derive";
import { useThisChat } from "./store";

/** Files run_python made in a chat without a working folder, each with a Download button. */
export function MadeFiles({ files }: { files: MadeFile[] }) {
  const chatId = useThisChat((s) => s.chat?.id);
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
            <span className="shrink-0 text-[11.5px] text-text-faint">{formatBytes(f.bytes)}</span>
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
