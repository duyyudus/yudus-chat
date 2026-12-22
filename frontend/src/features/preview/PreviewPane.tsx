/**
 * The preview pane beside the chat: one file of the chat's folder, shown as it is. HTML runs in
 * a sandboxed frame (its own opaque origin: it can't reach the app's API), images show as
 * images, PDF and Office files as a page made from them, Markdown rendered, other text highlighted. It asks every second or so whether the file
 * changed, and reloads when it did.
 *
 * `PreviewBody` is what it shows; the pane itself (PaneShell.tsx) is shared with the browser
 * (BrowserPane.tsx), which takes its place while it is open.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { Markdown } from "@/components/Markdown";
import { EyeIcon, ExternalIcon, RefreshIcon, SearchIcon, XIcon } from "@/components/icons";
import { BrowserPane } from "./BrowserPane";
import { iconButton, Note, PaneShell } from "./PaneShell";
import { getPreview, languageOf, usePreview, type PreviewInfo } from "./store";

const POLL_MS = 1500;
const HIGHLIGHT_MAX = 300_000; // characters; past this, text shows plain
const SANDBOX = "allow-scripts allow-forms allow-modals";

function fenced(code: string, lang: string): string {
  const longest = Math.max(2, ...(code.match(/`+/g) ?? []).map((m) => m.length));
  const fence = "`".repeat(longest + 1);
  return `${fence}${lang}\n${code}\n${fence}`;
}

function useVisible(): boolean {
  const [visible, setVisible] = useState(() => document.visibilityState === "visible");
  useEffect(() => {
    const on = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", on);
    return () => document.removeEventListener("visibilitychange", on);
  }, []);
  return visible;
}

/** The pane for this chat: its browser, or a file of its folder. `folderChat` is the chat if it
 * has a folder. */
export function SidePane({
  chatId,
  folderChat,
}: {
  chatId: string | null;
  folderChat: string | null;
}) {
  const browser = usePreview((s) => s.browser);
  if (chatId && browser === chatId) return <BrowserPane key={chatId} chatId={chatId} />;
  return <PreviewPane chatId={folderChat} />;
}

function PreviewPane({ chatId }: { chatId: string | null }) {
  const target = usePreview((s) => s.target);
  if (!chatId || !target || target.chatId !== chatId) return null;
  return <OpenPane chatId={chatId} path={target.path} />;
}

function OpenPane({ chatId, path }: { chatId: string; path: string }) {
  const visible = useVisible();
  const setPicker = usePreview((s) => s.setPicker);
  const [nonce, setNonce] = useState(0);
  const { data, error, isFetching, refetch } = useQuery({
    queryKey: ["preview", chatId, path],
    queryFn: () => getPreview(chatId, path),
    refetchInterval: visible ? POLL_MS : false,
    retry: false,
  });
  // Ctrl+P pressed in the shown page, whose keys don't reach the app (routes/preview.py, KEYS).
  useEffect(() => {
    const on = (e: MessageEvent) => {
      const frame = document.querySelector<HTMLIFrameElement>("iframe[data-preview]");
      if (e.data === "yudus:open-file" && frame && e.source === frame.contentWindow) {
        setPicker(chatId);
      }
    };
    window.addEventListener("message", on);
    return () => window.removeEventListener("message", on);
  }, [chatId, setPicker]);
  // Changes when the file does, or on Reload: what the body keys its content on.
  const version = data ? `${data.mtime}:${data.size}:${nonce}` : String(nonce);
  return (
    <PaneFrame
      title={data?.path ?? path}
      onPick={() => setPicker(chatId)}
      href={data?.url}
      busy={isFetching}
      onReload={() => {
        setNonce((n) => n + 1);
        void refetch();
      }}
    >
      {data ? (
        <PreviewBody info={data} version={version} />
      ) : error ? (
        <Note>{error instanceof Error ? error.message : String(error)}</Note>
      ) : (
        <Note>Loading…</Note>
      )}
    </PaneFrame>
  );
}

function PaneFrame({
  title,
  href,
  busy,
  onReload,
  onPick,
  children,
}: {
  title: string;
  onPick: () => void;
  href?: string;
  busy: boolean;
  onReload: () => void;
  children: ReactNode;
}) {
  const close = usePreview((s) => s.close);
  return (
    <PaneShell
      label="Preview"
      header={
        <>
          <EyeIcon size={16} className="ml-1 shrink-0 text-accent" />
          <span
            title={title}
            className="min-w-0 flex-1 truncate pl-1.5 font-mono text-[12.5px] text-text-soft"
          >
            {title}
          </span>
          <button
            type="button"
            aria-label="Open another file"
            title="Open another file"
            onClick={onPick}
            className={iconButton}
          >
            <SearchIcon size={15} />
          </button>
          <button
            type="button"
            aria-label="Reload"
            title="Reload"
            onClick={onReload}
            className={iconButton}
          >
            <RefreshIcon size={15} className={busy ? "opacity-60" : ""} />
          </button>
          {href && (
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              aria-label="Open in a new tab"
              title="Open in a new tab"
              className={iconButton}
            >
              <ExternalIcon size={15} />
            </a>
          )}
          <button
            type="button"
            aria-label="Close preview"
            title="Close"
            onClick={close}
            className={iconButton}
          >
            <XIcon size={15} />
          </button>
        </>
      }
    >
      {children}
    </PaneShell>
  );
}

/** What the pane shows for a file, by its kind. */
function PreviewBody({ info, version }: { info: PreviewInfo; version: string }) {
  if (info.kind === "html") {
    return (
      <iframe
        data-preview
        key={version}
        title={info.path}
        src={info.url}
        sandbox={SANDBOX}
        referrerPolicy="no-referrer"
        className="size-full border-0 bg-white"
      />
    );
  }
  if (info.kind === "document") {
    // A page the backend makes from the PDF or Office file. Its policy allows one script, ours.
    return (
      <iframe
        data-preview
        key={version}
        title={info.path}
        src={`${info.url}?view=1`}
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
        className="size-full border-0 bg-white"
      />
    );
  }
  if (info.kind === "image") {
    return (
      <div className="flex size-full items-center justify-center overflow-auto p-6">
        <img
          src={`${info.url}?v=${encodeURIComponent(version)}`}
          alt={info.path}
          className="max-h-full max-w-full rounded-md object-contain shadow-sm [background:repeating-conic-gradient(#8881_0_25%,transparent_0_50%)_0_0/16px_16px]"
        />
      </div>
    );
  }
  if (info.kind === "markdown" || info.kind === "text") {
    return <TextBody info={info} version={version} />;
  }
  return (
    <Note>
      This kind of file can't be shown here.{" "}
      <a href={info.url} target="_blank" rel="noopener noreferrer" className="text-link">
        Open it in a new tab
      </a>
      .
    </Note>
  );
}

function TextBody({ info, version }: { info: PreviewInfo; version: string }) {
  const { data, error } = useQuery({
    queryKey: ["preview-text", info.url, version],
    queryFn: async () => {
      const res = await fetch(info.url, { cache: "no-store" });
      if (!res.ok) throw new Error(`Couldn't load ${info.path} (${res.status})`);
      return res.text();
    },
    retry: false,
    // Keep showing the old text while the new one loads, so the pane doesn't flash.
    placeholderData: (prev) => prev,
  });
  if (error) return <Note>{error.message}</Note>;
  if (data === undefined) return <Note>Loading…</Note>;
  let body: ReactNode;
  if (info.kind === "markdown") body = <Markdown>{data}</Markdown>;
  else if (data.length > HIGHLIGHT_MAX)
    body = <pre className="font-mono text-[12px] whitespace-pre-wrap">{data}</pre>;
  else body = <Markdown>{fenced(data, languageOf(info.path))}</Markdown>;
  return (
    <div
      className={`size-full overflow-auto px-6 py-5 ${info.kind === "text" ? "preview-text" : "reply"}`}
    >
      {body}
    </div>
  );
}
