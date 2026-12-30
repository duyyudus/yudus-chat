/**
 * The browser beside the chat: the page the agent uses, as pictures from the backend's browser
 * (routes/browser.py), with the user's mouse and keyboard sent back. Both use the same page.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  ExternalIcon,
  GlobeIcon,
  PlusIcon,
  RefreshIcon,
  XIcon,
} from "@/components/icons";
import { useThisChat } from "@/features/chat/store";
import { formatBytes } from "@/lib/files";
import { iconButton, Note, PaneShell } from "./PaneShell";
import { modifiersOf, SENT_KEYS, toAddress } from "./browserInput";
import { usePreview } from "./store";

interface BrowserTab {
  id: string;
  title: string;
  url: string;
  current: boolean;
}

interface PageState {
  url: string;
  title: string;
  loading: boolean;
  dialog: { kind: string; message: string; default?: string } | null;
  tabs: BrowserTab[];
  /** Files the page offered, not in the chat's folder yet. */
  files?: Offered[];
}

interface Offered {
  id: string;
  name: string;
  size: number;
  total: number;
  ready: boolean;
  /** It is saved once nothing runs in the folder any more. */
  waiting: boolean;
  /** It is being saved right now, by the model or the user. */
  taken: boolean;
}

/** A select's options: its own menu isn't part of the page's picture, so the pane draws one. */
interface Choices {
  ref: number;
  x: number;
  y: number;
  width: number;
  options: string[];
  value: string;
}

type Status = "connecting" | "open" | "lost" | "replaced";

export function BrowserPane({ chatId }: { chatId: string }) {
  const closePane = usePreview((s) => s.closeBrowser);
  const [attempt, setAttempt] = useState(0);
  const [status, setStatus] = useState<Status>("connecting");
  const [page, setPage] = useState<PageState | null>(null);
  const [choices, setChoices] = useState<Choices | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<{ path: string; folder: string } | null>(null);
  // Where a file is saved: the folder the user sees, once the backend has it too.
  const folder = useThisChat((s) => s.chat?.work_dir ?? "");
  const pending = useThisChat((s) => !!s.unsaved?.folder);
  const socket = useRef<WebSocket | null>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const keys = useRef<HTMLTextAreaElement>(null);
  const cutting = useRef(false);

  const send = useCallback((message: object) => {
    if (socket.current?.readyState === WebSocket.OPEN) {
      socket.current.send(JSON.stringify(message));
    }
  }, []);

  useEffect(() => {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${scheme}://${location.host}/api/chats/${chatId}/browser`);
    ws.binaryType = "blob";
    socket.current = ws;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let ended = false;
    const size = () => {
      const r = box.current?.getBoundingClientRect();
      if (r && r.width > 0) send({ type: "size", width: r.width, height: r.height });
    };
    ws.onopen = () => {
      setStatus("open");
      setError(null);
      size();
    };
    ws.onmessage = async (e: MessageEvent<Blob | string>) => {
      if (typeof e.data !== "string") {
        const image = await createImageBitmap(e.data).catch(() => null);
        const c = canvas.current;
        if (!image || !c || ended) return;
        if (c.width !== image.width || c.height !== image.height) {
          c.width = image.width;
          c.height = image.height;
        }
        c.getContext("2d")?.drawImage(image, 0, 0);
        image.close();
        return;
      }
      const m = JSON.parse(e.data) as { type: string } & Record<string, unknown>;
      if (m.type === "state") {
        setPage(m as unknown as PageState);
        if ((m as unknown as PageState).loading) setError(null);
      } else if (m.type === "list") setChoices(m as unknown as Choices);
      else if (m.type === "error") setError(String(m.message));
      else if (m.type === "saved") {
        setError(null);
        setSaved({ path: String(m.path), folder: String(m.folder) });
      } else if (m.type === "copied") {
        const text = String(m.text);
        if (text) {
          void navigator.clipboard?.writeText(text).catch(() => {});
          if (cutting.current) send({ type: "key", key: "Delete" });
        }
        cutting.current = false;
      } else if (m.type === "replaced") {
        ended = true;
        setStatus("replaced");
        ws.close();
      }
    };
    ws.onclose = () => {
      if (ended) return;
      setStatus("lost");
      retry = setTimeout(() => setAttempt((n) => n + 1), 2000);
    };
    // The page is laid out anew when the pane has its new size, not all along the way.
    let later: ReturnType<typeof setTimeout> | undefined;
    const watch = new ResizeObserver(() => {
      clearTimeout(later);
      later = setTimeout(size, 200);
    });
    if (box.current) watch.observe(box.current);
    return () => {
      ended = true;
      clearTimeout(retry);
      clearTimeout(later);
      watch.disconnect();
      ws.close();
    };
  }, [chatId, attempt, send]);

  // --- the mouse: positions as shares of the page's width and height ---
  const move = useRef<{ x: number; y: number; buttons: number; modifiers: number } | null>(null);
  const at = (e: { clientX: number; clientY: number }) => {
    const r = canvas.current!.getBoundingClientRect();
    return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height };
  };
  const flush = useCallback(() => {
    const m = move.current;
    move.current = null;
    if (m) send({ type: "mouse", action: "move", ...m });
  }, [send]);
  const press = (action: "down" | "up", e: React.PointerEvent) => {
    flush();
    send({
      type: "mouse",
      action,
      ...at(e),
      button: e.button,
      buttons: e.buttons,
      clicks: Math.max(1, clicks.current),
      modifiers: modifiersOf(e),
    });
  };
  const clicks = useRef(0);
  const lastDown = useRef({ time: 0, x: 0, y: 0 });

  useEffect(() => {
    const c = canvas.current;
    if (!c) return;
    // React's wheel listener can't stop the pane from scrolling (it is passive).
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = c.getBoundingClientRect();
      const lines = e.deltaMode === 1 ? 30 : 1;
      send({
        type: "mouse",
        action: "wheel",
        x: (e.clientX - r.left) / r.width,
        y: (e.clientY - r.top) / r.height,
        dx: e.deltaX * lines,
        dy: e.deltaY * lines,
      });
    };
    c.addEventListener("wheel", onWheel, { passive: false });
    return () => c.removeEventListener("wheel", onWheel);
  }, [send]);

  // --- the keyboard: a hidden field takes it, so input methods and pasting work ---
  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return;
    const ctrl = e.ctrlKey || e.metaKey;
    const key = e.key.toLowerCase();
    if (ctrl && !e.altKey && (key === "c" || key === "x")) {
      cutting.current = key === "x";
      send({ type: "copy" });
    } else if (ctrl && !e.altKey && (key === "a" || key === "z" || key === "y")) {
      send({ type: "key", key, modifiers: 2 });
    } else if (!ctrl && SENT_KEYS.has(e.key)) {
      send({ type: "key", key: e.key, modifiers: modifiersOf(e) });
    } else return; // letters arrive as input below, pasting as onPaste, the rest is the app's
    e.preventDefault();
    e.stopPropagation();
  };
  const typed = (el: HTMLTextAreaElement) => {
    if (el.value) send({ type: "text", text: el.value });
    el.value = "";
  };

  const blank = !page || !page.url || page.url === "about:blank";
  return (
    <PaneShell
      label="Browser"
      header={
        <>
          <GlobeIcon size={16} className="mr-0.5 ml-1 shrink-0 text-accent" />
          <button
            type="button"
            aria-label="Back"
            title="Back"
            onClick={() => send({ type: "back" })}
            className={iconButton}
          >
            <ChevronLeftIcon size={15} />
          </button>
          <button
            type="button"
            aria-label="Forward"
            title="Forward"
            onClick={() => send({ type: "forward" })}
            className={`${iconButton} @max-[420px]:hidden`}
          >
            <ChevronRightIcon size={15} />
          </button>
          <button
            type="button"
            aria-label={page?.loading ? "Stop loading" : "Reload"}
            title={page?.loading ? "Stop loading" : "Reload"}
            onClick={() => send({ type: page?.loading ? "stop" : "reload" })}
            className={iconButton}
          >
            {page?.loading ? <XIcon size={15} /> : <RefreshIcon size={15} />}
          </button>
          <AddressBar
            url={blank ? "" : page.url}
            onGo={(url) => {
              setError(null);
              send({ type: "go", url });
              keys.current?.focus();
            }}
          />
          <button
            type="button"
            aria-label="New tab"
            title="New tab"
            onClick={() => send({ type: "new_tab" })}
            className={iconButton}
          >
            <PlusIcon size={15} />
          </button>
          {!blank && (
            <a
              href={page.url}
              target="_blank"
              rel="noopener noreferrer"
              aria-label="Open in your own browser"
              title="Open in your own browser"
              className={`${iconButton} @max-[420px]:hidden`}
            >
              <ExternalIcon size={15} />
            </a>
          )}
          <button
            type="button"
            aria-label="Close the browser pane"
            title="Close"
            onClick={() => closePane()}
            className={iconButton}
          >
            <XIcon size={15} />
          </button>
        </>
      }
    >
      <div className="flex h-full flex-col">
        {page && page.tabs.length > 1 && (
          <div role="tablist" className="flex shrink-0 gap-1 overflow-x-auto px-2 py-1.5">
            {page.tabs.map((t) => (
              <div
                key={t.id}
                className={`flex h-7 max-w-[180px] min-w-0 shrink-0 items-center rounded-md text-[12px] ${t.current ? "bg-surface-2 text-text" : "text-text-muted hover:bg-surface"}`}
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={t.current}
                  title={t.title || t.url}
                  onClick={() => send({ type: "tab", id: t.id })}
                  className="min-w-0 truncate py-1 pl-2.5"
                >
                  {t.title || t.url || "New tab"}
                </button>
                <button
                  type="button"
                  aria-label={`Close ${t.title || "tab"}`}
                  onClick={() => send({ type: "close_tab", id: t.id })}
                  className="flex size-7 shrink-0 items-center justify-center hover:text-text"
                >
                  <XIcon size={11} />
                </button>
              </div>
            ))}
          </div>
        )}
        {error && (
          <p role="alert" className="shrink-0 bg-surface px-4 py-2 text-[12.5px] text-text-soft">
            {error}
          </p>
        )}
        {(page?.files ?? []).map((f) => (
          <div
            key={f.id}
            className="flex shrink-0 items-center gap-2 bg-surface px-4 py-1.5 text-[12.5px] text-text-soft"
          >
            <span className="min-w-0 truncate" title={f.name}>
              {f.name}
            </span>
            <span className="shrink-0 text-text-muted">
              {f.taken
                ? "Saving…"
                : f.waiting
                  ? "Waiting for the folder…"
                  : f.ready
                    ? formatBytes(f.size)
                    : f.total > 0
                      ? `${Math.floor((f.size / f.total) * 100)}%`
                      : "Downloading…"}
            </span>
            <button
              type="button"
              disabled={!f.ready || f.waiting || f.taken || pending}
              title={
                pending
                  ? "The chat's new folder isn't saved yet"
                  : f.waiting
                    ? "Something is running in this folder. The file is saved after that."
                    : `Save it in ${folder || "the chat's own folder"}`
              }
              onClick={() => {
                setSaved(null);
                send({ type: "save_file", id: f.id, folder });
              }}
              className="ml-auto shrink-0 rounded-md px-2 py-1 text-accent hover:bg-surface-2 disabled:opacity-50"
            >
              Save
            </button>
            <button
              type="button"
              aria-label={`Don't save ${f.name}`}
              title="Don't save"
              disabled={f.taken}
              onClick={() => send({ type: "drop_file", id: f.id })}
              className={iconButton}
            >
              <XIcon size={12} />
            </button>
          </div>
        ))}
        {saved && (
          <div
            role="status"
            className="flex shrink-0 items-center gap-2 bg-surface px-4 py-1.5 text-[12.5px] text-text-soft"
          >
            <span className="min-w-0 break-words">
              Saved {saved.path} in {saved.folder || "the chat's own folder"}
            </span>
            <button
              type="button"
              aria-label="Close this note"
              onClick={() => setSaved(null)}
              className={`${iconButton} ml-auto`}
            >
              <XIcon size={12} />
            </button>
          </div>
        )}
        <div
          ref={box}
          className="relative min-h-0 flex-1 overflow-hidden focus-within:shadow-[inset_0_0_0_1px_var(--color-accent)]"
        >
          <canvas
            ref={canvas}
            width={1}
            height={1}
            data-browser
            className={`block size-full touch-none ${blank ? "invisible" : ""}`}
            onContextMenu={(e) => e.preventDefault()}
            onPointerDown={(e) => {
              e.preventDefault();
              e.currentTarget.setPointerCapture(e.pointerId);
              keys.current?.focus({ preventScroll: true });
              setChoices(null);
              const last = lastDown.current;
              const near = Math.abs(e.clientX - last.x) < 5 && Math.abs(e.clientY - last.y) < 5;
              clicks.current = near && e.timeStamp - last.time < 450 ? clicks.current + 1 : 1;
              lastDown.current = { time: e.timeStamp, x: e.clientX, y: e.clientY };
              press("down", e);
            }}
            onPointerUp={(e) => press("up", e)}
            onPointerMove={(e) => {
              if (!move.current) requestAnimationFrame(flush);
              move.current = { ...at(e), buttons: e.buttons, modifiers: modifiersOf(e) };
            }}
          />
          <textarea
            ref={keys}
            aria-label="Keyboard input for the page"
            autoCapitalize="off"
            autoComplete="off"
            spellCheck={false}
            className="pointer-events-none absolute top-0 left-0 size-px resize-none opacity-0"
            onKeyDown={onKeyDown}
            onInput={(e) => {
              if (!(e.nativeEvent as InputEvent).isComposing) typed(e.currentTarget);
            }}
            onCompositionEnd={(e) => typed(e.currentTarget)}
            onPaste={(e) => {
              e.preventDefault();
              const text = e.clipboardData.getData("text/plain");
              if (text) send({ type: "text", text });
            }}
          />
          {status !== "open" ? (
            <Cover>
              {status === "replaced" ? (
                <>
                  This browser is shown in another window.{" "}
                  <button
                    type="button"
                    className="text-link hover:underline"
                    onClick={() => {
                      setStatus("connecting");
                      setAttempt((n) => n + 1);
                    }}
                  >
                    Show it here
                  </button>
                </>
              ) : status === "lost" ? (
                "Connecting again…"
              ) : (
                "Starting the browser…"
              )}
            </Cover>
          ) : (
            blank &&
            !error && (
              <Cover>
                {page?.loading
                  ? "Loading…"
                  : "Type an address or a search above. The model sees and uses this page too."}
              </Cover>
            )
          )}
          {choices && (
            <ChoiceMenu
              choices={choices}
              onClose={() => {
                setChoices(null);
                keys.current?.focus({ preventScroll: true });
              }}
              onPick={(option) => {
                setChoices(null);
                keys.current?.focus({ preventScroll: true });
                send({ type: "choose", ref: choices.ref, option });
              }}
            />
          )}
          {page?.dialog && (
            <PageQuestion
              key={page.dialog.message}
              dialog={page.dialog}
              onAnswer={(accept, text) => send({ type: "dialog", accept, text })}
            />
          )}
        </div>
      </div>
    </PaneShell>
  );
}

function Cover({ children }: { children: React.ReactNode }) {
  return (
    <div className="absolute inset-0 bg-bg/80">
      <Note>{children}</Note>
    </div>
  );
}

function AddressBar({ url, onGo }: { url: string; onGo: (url: string) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <form
      className="min-w-0 flex-1"
      onSubmit={(e) => {
        e.preventDefault();
        const to = toAddress(draft ?? url);
        if (to) onGo(to);
        setDraft(null);
      }}
    >
      <input
        aria-label="Address"
        placeholder="Address or search"
        value={draft ?? url}
        onFocus={(e) => e.currentTarget.select()}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => setDraft(null)}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            setDraft(null);
            e.currentTarget.blur();
          }
        }}
        spellCheck={false}
        className="h-8 w-full rounded-lg border border-border bg-surface px-2.5 text-[12.5px] text-text-soft outline-none focus:border-accent"
      />
    </form>
  );
}

function ChoiceMenu({
  choices,
  onPick,
  onClose,
}: {
  choices: Choices;
  onPick: (option: string) => void;
  onClose: () => void;
}) {
  const below = choices.y < 0.6;
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = list.current;
    const chosen = el?.querySelector<HTMLElement>('[aria-selected="true"]');
    (chosen ?? el?.querySelector("button"))?.focus();
  }, [choices]);
  const onKeyDown = (e: React.KeyboardEvent) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (e.key === "Escape" || e.key === "Tab") onClose();
    else if (step) {
      const all = [...(list.current?.querySelectorAll("button") ?? [])];
      all[all.indexOf(document.activeElement as HTMLButtonElement) + step]?.focus();
    } else return; // Enter and Space press the option
    e.preventDefault();
    e.stopPropagation();
  };
  return (
    <>
      <div
        className="absolute inset-0"
        onMouseDown={(e) => e.preventDefault()} // the keyboard stays with the page
        onClick={onClose}
      />
      <div
        ref={list}
        onKeyDown={onKeyDown}
        role="listbox"
        aria-label="Options"
        style={{
          left: `${Math.min(choices.x, 0.6) * 100}%`,
          minWidth: `${choices.width * 100}%`,
          ...(below
            ? { top: `${choices.y * 100}%`, maxHeight: `${(1 - choices.y) * 95}%` }
            : { bottom: `${(1 - choices.y) * 100 + 3}%`, maxHeight: `${choices.y * 90}%` }),
        }}
        className="absolute max-w-[90%] overflow-y-auto rounded-lg border border-border bg-card py-1 text-[13px] shadow-lg"
      >
        {choices.options.map((o, i) => (
          <button
            key={i}
            type="button"
            role="option"
            aria-selected={o === choices.value}
            onClick={() => onPick(o)}
            className={`block w-full truncate px-3 py-1.5 text-left hover:bg-surface-2 focus:bg-surface-2 focus:outline-none ${o === choices.value ? "text-accent" : ""}`}
          >
            {o || "\u00a0"}
          </button>
        ))}
      </div>
    </>
  );
}

function PageQuestion({
  dialog,
  onAnswer,
}: {
  dialog: NonNullable<PageState["dialog"]>;
  onAnswer: (accept: boolean, text?: string) => void;
}) {
  const [text, setText] = useState(dialog.default ?? "");
  const prompt = dialog.kind === "prompt";
  const btn = "h-8 rounded-lg px-3 text-[13px]";
  return (
    <div className="absolute inset-0 flex items-start justify-center bg-black/40 p-6">
      <form
        role="alertdialog"
        aria-label="The page asks"
        onSubmit={(e) => {
          e.preventDefault();
          onAnswer(true, prompt ? text : undefined);
        }}
        className="flex w-full max-w-[380px] flex-col gap-3 rounded-xl border border-border bg-card p-4 text-[13.5px]"
      >
        <p className="max-h-60 overflow-y-auto whitespace-pre-wrap">{dialog.message}</p>
        {prompt && (
          <input
            autoFocus
            aria-label="Answer"
            value={text}
            onChange={(e) => setText(e.target.value)}
            className="h-9 rounded-lg border border-border bg-surface px-2.5 outline-none focus:border-accent"
          />
        )}
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={() => onAnswer(false)}
            className={`${btn} border border-border text-text-soft hover:bg-surface-2`}
          >
            Cancel
          </button>
          <button type="submit" className={`${btn} bg-accent text-on-accent hover:brightness-110`}>
            OK
          </button>
        </div>
      </form>
    </div>
  );
}
