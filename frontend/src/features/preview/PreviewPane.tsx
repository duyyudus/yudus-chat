/**
 * The preview pane beside the chat: one file, of the chat's folder or elsewhere on the
 * computer, shown as it is. HTML of the folder runs in
 * a sandboxed frame (its own opaque origin: it can't reach the app's API), images show as
 * images, PDF and Office files as a page made from them, Markdown rendered, other text highlighted. It asks every second or so whether the file
 * changed, and reloads when it did.
 *
 * `PreviewBody` is what it shows; the pane itself (PaneShell.tsx) is shared with the browser
 * (BrowserPane.tsx), which takes its place while it is open.
 */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Markdown } from "@/components/Markdown";
import { EyeIcon, ExternalIcon, RefreshIcon, SearchIcon, XIcon } from "@/components/icons";
import { BrowserPane } from "./BrowserPane";
import { iconButton, Note, PaneShell } from "./PaneShell";
import { checkFile, getPicture, getText, languageOf, usePreview, type PreviewInfo } from "./store";

const POLL_MS = 1500;
const HIGHLIGHT_MAX = 300_000; // characters; past this, text shows plain
/** How long to wait before the content of a file is asked for again, after so many failures. */
const again = (failures: number) => Math.min(1000 * 2 ** failures, 15_000);
/** How long a frame may load before a newer version takes its place. */
const FRAME_LIMIT = 20_000;
/** How long what is shown may be old before the pane says so. */
const LATE_MS = 1500;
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
  return <OpenPane chatId={chatId} path={target.path} folder={target.folder} />;
}

function OpenPane({ chatId, path, folder }: { chatId: string; path: string; folder?: string }) {
  const visible = useVisible();
  const setPicker = usePreview((s) => s.setPicker);
  const [nonce, setNonce] = useState(0);
  const {
    data: last,
    error,
    errorUpdateCount: failed,
    isFetching,
    refetch,
  } = useQuery({
    queryKey: ["preview", chatId, path, folder],
    queryFn: ({ signal }) => checkFile(chatId, path, folder, signal),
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
  // The last clear answer holds: with an error nobody knows, so what was there stays, marked as old,
  // and what was gone stays gone. It asks on, so either way it recovers.
  const data = last?.info;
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
        <div className="flex size-full flex-col">
          {error && (
            <p role="alert" className="shrink-0 bg-surface px-4 py-2 text-[12.5px] text-danger">
              This may be out of date: the file can&apos;t be checked right now.
            </p>
          )}
          <div className="min-h-0 flex-1">
            <PreviewBody info={data} nonce={nonce} />
          </div>
        </div>
      ) : last && !last.info ? (
        <Note>
          {last.refused}
          {last.gone && ". If it comes back, it shows here again."}
        </Note>
      ) : failed > 0 ? (
        <Note>This file can&apos;t be loaded right now. Trying again…</Note>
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

interface BodyProps {
  info: PreviewInfo;
  /** How often the user pressed Reload. */
  nonce: number;
}

/** What the pane shows for a file, by its kind. */
function PreviewBody({ info, nonce }: BodyProps) {
  if (info.kind === "html" || info.kind === "document")
    return <FrameBody key={info.url} info={info} nonce={nonce} />;
  if (info.kind === "image") {
    return <ImageBody key={info.url} info={info} nonce={nonce} />;
  }
  if (info.kind === "markdown" || info.kind === "text") {
    return <TextBody key={info.url} info={info} nonce={nonce} />;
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

const CantLoad = ({ info }: { info: PreviewInfo }) => (
  <Note>{info.path} can&apos;t be loaded right now. Trying again…</Note>
);

/** A page in a frame of its own. While it loads, a newer version waits, so that a file which goes on
 *  changing is seen too; then it stays for as long as it took. */
function FrameBody({ info, nonce }: BodyProps) {
  const [asking, setAsking] = useState({ version: info.version, nonce });
  const [free, setFree] = useState(false);
  const start = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  if (asking.nonce !== nonce || (free && asking.version !== info.version)) {
    setAsking({ version: info.version, nonce });
    setFree(false);
  }
  useEffect(() => {
    start.current = Date.now();
    timer.current = setTimeout(() => setFree(true), FRAME_LIMIT); // it doesn't say if it fails
    return () => clearTimeout(timer.current);
  }, [asking]);
  const document_ = info.kind === "document";
  return (
    <iframe
      data-preview
      key={`${asking.version}:${asking.nonce}`}
      title={info.path}
      // For a document, a page the backend makes from it. Its policy allows one script, ours.
      src={document_ ? `${info.url}?view=1` : info.url}
      sandbox={document_ ? "allow-scripts" : SANDBOX}
      referrerPolicy="no-referrer"
      onLoad={() => {
        clearTimeout(timer.current);
        const took = Math.min(Date.now() - start.current, FRAME_LIMIT);
        timer.current = setTimeout(() => setFree(true), took);
      }}
      className="size-full border-0 bg-white"
    />
  );
}

/** The content of a file, asked for until it is there. One request ends before the next begins, also
 *  if the file changes meanwhile: else one that goes on changing would never be seen. `failing`: what
 *  there is (if anything) is old, and the new one can't be loaded now. `late`: it is old for a while. */
function useContent<T extends string | Blob>(
  info: PreviewInfo,
  nonce: number,
  load: (info: PreviewInfo, stop: AbortSignal) => Promise<T>,
) {
  const [asking, setAsking] = useState({ version: info.version, nonce });
  const { data, failureCount, isPlaceholderData, fetchStatus } = useQuery({
    queryKey: ["preview-content", info.url, asking.version, asking.nonce],
    queryFn: ({ signal }) => load(info, signal),
    // Only while the window can be seen.
    retry: true,
    retryDelay: again,
    // Keep showing the old one while the new one loads, so the pane doesn't flash.
    placeholderData: keepPreviousData,
    // But not after it was gone from the screen: a file that comes back can be another one, also
    // with the same size and time.
    gcTime: 0,
  });
  const changed = asking.version !== info.version;
  if (asking.nonce !== nonce || (changed && fetchStatus === "idle")) {
    setAsking({ version: info.version, nonce });
  }
  const old = data !== undefined && (changed || isPlaceholderData);
  const [late, setLate] = useState(false);
  useEffect(() => {
    if (!old) return;
    const t = setTimeout(() => setLate(true), LATE_MS);
    return () => {
      clearTimeout(t);
      setLate(false);
    };
  }, [old]);
  const failing = failureCount > 0 && (data === undefined || isPlaceholderData);
  return { data, failing, late: old && late };
}

const Updating = () => (
  <p
    role="status"
    className="pointer-events-none absolute right-4 bottom-3 rounded-md bg-surface px-2.5 py-1 text-[12px] text-text-soft shadow-sm"
  >
    The file has changed. Updating…
  </p>
);

function ImageBody({ info, nonce }: BodyProps) {
  const { data, failing, late } = useContent(info, nonce, getPicture);
  const [damaged, setDamaged] = useState<Blob | null>(null);
  const show = useCallback(
    (img: HTMLImageElement | null) => {
      if (!img || !data) return;
      const url = URL.createObjectURL(data);
      img.src = url;
      return () => URL.revokeObjectURL(url);
    },
    [data],
  );
  if (failing) return <CantLoad info={info} />;
  if (data === undefined) return <Note>Loading…</Note>;
  if (damaged === data) return <Note>{info.path} can&apos;t be shown: it may be damaged.</Note>;
  return (
    <div className="relative size-full">
      <div className="flex size-full items-center justify-center overflow-auto p-6">
        <img
          ref={show}
          alt={info.path}
          onError={() => setDamaged(data)}
          className="max-h-full max-w-full rounded-md object-contain shadow-sm [background:repeating-conic-gradient(#8881_0_25%,transparent_0_50%)_0_0/16px_16px]"
        />
      </div>
      {late && <Updating />}
    </div>
  );
}

function TextBody({ info, nonce }: BodyProps) {
  const { data, failing, late } = useContent(info, nonce, getText);
  if (failing) return <CantLoad info={info} />;
  if (data === undefined) return <Note>Loading…</Note>;
  let body: ReactNode;
  if (info.kind === "markdown") body = <Markdown>{data}</Markdown>;
  else if (data.length > HIGHLIGHT_MAX)
    body = <pre className="font-mono text-[12px] whitespace-pre-wrap">{data}</pre>;
  else body = <Markdown>{fenced(data, languageOf(info.path))}</Markdown>;
  return (
    <div className="relative size-full">
      <div
        className={`size-full overflow-auto px-6 py-5 ${info.kind === "text" ? "preview-text" : "reply"}`}
      >
        {body}
      </div>
      {late && <Updating />}
    </div>
  );
}
