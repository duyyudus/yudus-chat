import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { DownloadIcon, ExpandIcon, RefreshIcon, XIcon } from "@/components/icons";
import { saveText } from "@/lib/desktop";
import type { ToolCall } from "./store";
import { arg } from "./toolCard";
import {
  currentTheme,
  fileName,
  framePage,
  readMessage,
  savedPage,
  WIDGET_SANDBOX,
} from "./widgetPage";

/** Until a widget has said how tall it is. */
const FIRST_HEIGHT = 240;
/** Widgets this far from the screen already load. */
const NEAR = "800px";
/** By reply and call: a chat that is opened again doesn't jump while its widgets load. */
const heights = new Map<string, number>();
const MOST_HEIGHTS = 500;

function keepHeight(key: string, height: number) {
  heights.delete(key); // so that the newest are last
  heights.set(key, height);
  if (heights.size > MOST_HEIGHTS) heights.delete(heights.keys().next().value!);
}

const btn =
  "flex size-7 shrink-0 items-center justify-center rounded-md text-text-muted hover:bg-surface-2 hover:text-text";

/**
 * An interactive page in the reply. It isn't inside its tool card, and expanding it doesn't move it
 * to another place in the document: a frame that moves starts over, and what the user set is lost.
 */
export function Widget({ call, replyId }: { call: ToolCall; replyId: string }) {
  const key = `${replyId}:${call.id}`; // models often number their calls anew in each reply
  const html = arg(call, "html");
  const title = arg(call, "title").trim() || "Widget";
  const boxRef = useRef<HTMLElement>(null);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const [near, setNear] = useState(false);
  const [run, setRun] = useState(0);
  const [height, setHeight] = useState(() => heights.get(key) ?? FIRST_HEIGHT);
  const [error, setError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState(false);
  const [large, setLarge] = useState(false);
  /** How tall it was in the reply: that room stays while it is large, so the chat doesn't jump. */
  const [room, setRoom] = useState(0);
  const largeRef = useRef(false);
  const heightRef = useRef(height);
  useLayoutEffect(() => {
    heightRef.current = height;
  }, [height]);

  useEffect(() => {
    const box = boxRef.current;
    if (!box || near) return;
    const seen = new IntersectionObserver(
      (entries) => entries.some((e) => e.isIntersecting) && setNear(true),
      { rootMargin: NEAR },
    );
    seen.observe(box);
    return () => seen.disconnect();
  }, [near]);

  useEffect(() => {
    const on = (e: MessageEvent) => {
      const inner = frameRef.current?.contentWindow?.[0];
      if (!inner || e.source !== inner) return;
      const said = readMessage(e.data);
      if (said?.kind === "error") setError((before) => before ?? said.text);
      else if (said?.kind === "escape") setLarge(false);
      else if (said && !largeRef.current) {
        keepHeight(key, said.height);
        setHeight(said.height);
      }
    };
    window.addEventListener("message", on);
    return () => window.removeEventListener("message", on);
  }, [key]);

  // New colors are sent to it: loading it again would lose what the user set.
  useEffect(() => {
    const watch = new MutationObserver(() =>
      frameRef.current?.contentWindow?.[0]?.postMessage(currentTheme(), "*"),
    );
    watch.observe(document.documentElement, { attributeFilter: ["data-theme", "data-palette"] });
    return () => watch.disconnect();
  }, []);

  // Over the whole window as a popover: it is then above everything, wherever it is in the page.
  // Before the browser paints, and before the page inside can say how tall it is in that size.
  useLayoutEffect(() => {
    const box = boxRef.current;
    if (!large || !box) return;
    const before = document.activeElement;
    largeRef.current = true;
    box.setAttribute("popover", "manual");
    box.showPopover();
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing) return;
      e.stopPropagation();
      setLarge(false);
    };
    // Tab goes round in it, not on to the chat below.
    const onFocus = (e: FocusEvent) => {
      if (!(e.target instanceof Node) || box.contains(e.target)) return;
      const first = box.querySelector("button");
      (e.relatedTarget === first ? closeRef.current : first)?.focus();
    };
    window.addEventListener("keydown", onKey, true);
    document.addEventListener("focusin", onFocus);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      document.removeEventListener("focusin", onFocus);
      box.removeAttribute("popover"); // hides the popover, and shows it in its place again
      largeRef.current = false;
      if (before instanceof HTMLElement) before.focus({ preventScroll: true });
    };
  }, [large]);

  // Back in the reply, it may have grown or shrunk meanwhile.
  useLayoutEffect(() => {
    if (large) return;
    const said = { widget: "measure", height: heightRef.current };
    frameRef.current?.contentWindow?.[0]?.postMessage(said, "*");
  }, [large]);

  const save = async () => {
    setSaveError(false);
    try {
      await saveText(fileName(title), savedPage(html, title, currentTheme()), "text/html");
    } catch {
      setSaveError(true);
    }
  };

  // The app's own tooltips are below a popover.
  const tip = (text: string) => (large ? { title: text } : { "data-tip": text });

  return (
    <div style={large ? { height: room } : undefined}>
      <section
        ref={boxRef}
        aria-label={title}
        role={large ? "dialog" : undefined}
        aria-modal={large || undefined}
        className={`flex flex-col overflow-hidden bg-card text-text ${
          large
            ? "fixed inset-0 m-0 size-full max-h-none max-w-none border-0 p-0"
            : "rounded-xl border border-surface-2"
        }`}
      >
        <header className="flex shrink-0 items-center gap-1 border-b border-surface-2 py-1.5 pr-2 pl-4">
          <h3 className="mr-auto min-w-0 truncate text-[13px] font-medium text-text-soft">
            {title}
          </h3>
          <button
            type="button"
            aria-label="Start the widget over"
            {...tip("Start over")}
            onClick={() => {
              setError(null);
              setSaveError(false);
              setRun(run + 1);
            }}
            className={btn}
          >
            <RefreshIcon size={14} />
          </button>
          <button
            type="button"
            aria-label="Save the widget as a file"
            {...tip("Save as HTML")}
            onClick={() => void save()}
            className={btn}
          >
            <DownloadIcon size={14} />
          </button>
          <button
            ref={closeRef}
            type="button"
            aria-label={large ? "Close the large view" : "Enlarge the widget"}
            {...tip(large ? "Close" : "Enlarge")}
            onClick={() => {
              setRoom(boxRef.current?.offsetHeight ?? 0);
              setLarge(!large);
            }}
            className={btn}
          >
            {large ? <XIcon size={15} /> : <ExpandIcon size={14} />}
          </button>
        </header>
        <div className={large ? "min-h-0 flex-1" : ""} style={large ? undefined : { height }}>
          {near && <Frame key={run} ref={frameRef} html={html} title={title} />}
        </div>
        {(error || saveError) && (
          <p
            role="alert"
            className="shrink-0 border-t border-surface-2 px-4 py-2 text-[12.5px] break-words text-danger"
          >
            {saveError
              ? "The widget couldn't be saved."
              : `Something in this widget failed: ${error}`}
          </p>
        )}
      </section>
    </div>
  );
}

function Frame({
  ref,
  html,
  title,
}: {
  ref: React.Ref<HTMLIFrameElement>;
  html: string;
  title: string;
}) {
  // Kept as it was made: a new page would start the widget over.
  const [page] = useState(() => framePage(html, currentTheme()));
  return (
    <iframe
      ref={ref}
      title={title}
      sandbox={WIDGET_SANDBOX}
      srcDoc={page}
      referrerPolicy="no-referrer"
      className="block size-full border-0"
    />
  );
}
