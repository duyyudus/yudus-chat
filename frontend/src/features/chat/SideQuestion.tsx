/** "Ask side question": a button next to text selected in the chat; and the popup of side chats. */

import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useUi } from "@/app/ui";
import { ChatBubbleIcon, SlidersIcon, XIcon } from "@/components/icons";
import { focusComposer } from "@/lib/focus";
import { toPlainText } from "@/lib/plainText";
import { findModel, useModels } from "@/lib/models";
import { ChatSettingsPanel } from "./ChatSettings";
import { placePopup, sideName, startSide, useSide, type Side } from "./side";
import { replyText } from "./derive";
import { ChatContext, selectPath, useChat, useSelection, useThisChat, type Passage } from "./store";
import { ChatComposer, Thread } from "./Thread";
import { pathTo } from "./tree";
import { useFollowScroll } from "./useFollowScroll";

/** The text selected in the chat and the last message it reaches into. */
function selectedPassage(area: HTMLElement): (Omit<Passage, "chatId"> & { rect: DOMRect }) | null {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;
  const range = sel.getRangeAt(0);
  const quote = sel.toString().trim();
  if (!quote || !area.contains(range.commonAncestorContainer)) return null;
  let messageId: string | undefined;
  for (const el of area.querySelectorAll<HTMLElement>("[data-message-id]")) {
    if (!range.intersectsNode(el)) continue;
    // A triple click ends at the very start of the next message: that one isn't selected.
    const part = document.createRange();
    part.selectNodeContents(el);
    if (range.compareBoundaryPoints(Range.START_TO_START, part) > 0) {
      part.setStart(range.startContainer, range.startOffset);
    }
    if (range.compareBoundaryPoints(Range.END_TO_END, part) < 0) {
      part.setEnd(range.endContainer, range.endOffset);
    }
    if (part.toString().trim()) messageId = el.dataset.messageId;
  }
  // A message that is still being sent has no id on the backend yet.
  if (!messageId || messageId.startsWith("tmp-")) return null;
  return { messageId, quote, rect: range.getBoundingClientRect() };
}

const BUTTON_WIDTH = 160;

export function AskAboutSelection({ scrollRef }: { scrollRef: RefObject<HTMLDivElement | null> }) {
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  useEffect(() => {
    const area = scrollRef.current;
    if (!area) return;
    let pressed = false;
    const place = () => {
      const found = pressed ? null : selectedPassage(area);
      if (!found) {
        setPos(null);
        return;
      }
      const { rect } = found;
      const box = area.getBoundingClientRect();
      // Above the selection; a long one that starts off screen has it at the top of the chat.
      if (rect.bottom < box.top || rect.top > box.bottom) {
        setPos(null);
        return;
      }
      setPos({
        left: Math.min(
          Math.max(rect.left + rect.width / 2 - BUTTON_WIDTH / 2, box.left + 8),
          box.right - BUTTON_WIDTH - 8,
        ),
        top: Math.max(rect.top - 42, box.top + 8),
      });
    };
    const onDown = () => {
      pressed = true;
    };
    const onUp = () => {
      pressed = false;
      // A click clears the old selection only after mouseup.
      setTimeout(place, 0);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("mouseup", onUp);
    document.addEventListener("selectionchange", place);
    area.addEventListener("scroll", place);
    window.addEventListener("resize", place);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("mouseup", onUp);
      document.removeEventListener("selectionchange", place);
      area.removeEventListener("scroll", place);
      window.removeEventListener("resize", place);
    };
  }, [scrollRef]);

  if (!pos) return null;
  return (
    <button
      type="button"
      // Keep the text selected, and the button in place, until the click.
      onMouseDown={(e) => {
        e.preventDefault();
        e.nativeEvent.stopImmediatePropagation();
      }}
      onClick={() => {
        const area = scrollRef.current;
        const found = area && selectedPassage(area);
        const chatId = useChat.getState().chat?.id;
        if (!found || !chatId) return;
        startSide({ chatId, messageId: found.messageId, quote: found.quote }, () => {
          window.getSelection()?.removeAllRanges();
          setPos(null);
        });
      }}
      style={{ left: pos.left, top: pos.top, width: BUTTON_WIDTH }}
      className="fixed z-30 flex h-8 items-center justify-center gap-1.5 rounded-lg border border-border bg-surface text-[12.5px] whitespace-nowrap text-text-soft shadow-[0_8px_24px_rgba(0,0,0,0.35)] hover:bg-surface-2 hover:text-text"
    >
      <ChatBubbleIcon size={14} /> Ask side question
    </button>
  );
}

/** Every chat's popup. They stay mounted, unsent text and all, and show next to their chat. */
export function SidePopups() {
  const sides = useSide((s) => s.sides);
  const openId = useChat((s) => s.chat?.id);
  const view = useUi((s) => s.view);
  return Object.values(sides).map((side) => (
    <ChatContext key={side.seq} value={side.store}>
      <Popup side={side} shown={view === "chat" && openId === side.passage.chatId} />
    </ChatContext>
  ));
}

const WIDTH = 520;
const HEIGHT = 560;

const chatPane = () => document.querySelector<HTMLElement>("[data-chat-pane]");

/** The popup's place in the chat, not over the pane beside it. Until it is moved: top right. */
function placeInChat(popup: HTMLElement | null, moved: { x: number; y: number } | null) {
  const pane = chatPane()?.getBoundingClientRect() ?? new DOMRect(0, 0, innerWidth, innerHeight);
  // The size it was given, by the user too, not the one it may be kept to now.
  const size = {
    width: parseFloat(popup?.style.width ?? "") || WIDTH,
    height: parseFloat(popup?.style.height ?? "") || HEIGHT,
  };
  return placePopup(pane, size, moved ?? { x: pane.right - WIDTH - 24, y: pane.top + 68 });
}

function Popup({ side, shown }: { side: Side; shown: boolean }) {
  const { chatId, messageId, quote } = side.passage;
  const messages = useThisChat((s) => s.messages);
  const leafId = useThisChat((s) => s.leafId);
  const path = useMemo(() => selectPath({ messages, leafId }), [messages, leafId]);
  const mainMessages = useChat((s) => s.messages);
  const before = useMemo(() => pathTo(mainMessages, messageId), [mainMessages, messageId]);
  const reply = useChat((s) => (quote ? undefined : s.messages[messageId]));
  const replyStart = useMemo(
    () =>
      reply
        ? toPlainText(reply.content.trim() || replyText(reply))
            .trim()
            .slice(0, 300)
        : "",
    [reply],
  );
  const name = sideName(side.passage);
  const allowed = useChat((s) => s.chat?.allow_tools);
  const selection = useSelection((s) => s.selection);
  const { data, isLoading } = useModels();
  const ready = !!findModel(data, selection?.endpointId, selection?.modelId);
  const { scrollRef, onScroll, stick } = useFollowScroll(path, null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [box, setBox] = useState(() => placeInChat(null, null));
  /** Where the user put it. It goes back there when the chat has room again. */
  const moved = useRef<{ x: number; y: number } | null>(null);
  const drag = useRef<{ dx: number; dy: number } | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  // A new passage: ready for the question.
  useEffect(() => {
    if (rootRef.current) focusComposer(rootRef.current);
  }, [side.passage]);

  // The chat changes size with the window, the sidebar and the pane beside it.
  useEffect(() => {
    const pane = chatPane();
    if (!shown || !pane) return;
    const observer = new ResizeObserver(() => setBox(placeInChat(rootRef.current, moved.current)));
    observer.observe(pane);
    return () => observer.disconnect();
  }, [shown]);

  const dismiss = () => {
    useSide.getState().close(chatId);
    focusComposer();
  };

  return (
    <div
      ref={rootRef}
      role="dialog"
      aria-label={name}
      data-side
      onKeyDown={(e) => {
        // Menus, the message editor and the message box (Stop) take Esc first.
        if (e.key !== "Escape" || e.shiftKey || e.defaultPrevented) return;
        if (e.nativeEvent.isComposing) return;
        e.preventDefault();
        if (settingsOpen) setSettingsOpen(false);
        else dismiss();
      }}
      style={{
        display: shown ? undefined : "none",
        ...box,
        width: WIDTH,
        height: HEIGHT,
      }}
      // In a narrow window the preview covers the chat, and the popup with it.
      className="fixed z-40 flex min-h-[320px] min-w-[320px] max-lg:z-25 resize flex-col overflow-hidden rounded-2xl border border-border bg-bg shadow-[0_16px_48px_rgba(0,0,0,0.5)]"
    >
      <div
        onPointerDown={(e) => {
          if (e.button !== 0 || (e.target as Element).closest("button")) return;
          const box = e.currentTarget.parentElement!.getBoundingClientRect();
          drag.current = { dx: e.clientX - box.left, dy: e.clientY - box.top };
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          if (!drag.current) return;
          const at = { x: e.clientX - drag.current.dx, y: e.clientY - drag.current.dy };
          const placed = placeInChat(rootRef.current, at);
          moved.current = { x: placed.left, y: placed.top };
          setBox(placed);
        }}
        onLostPointerCapture={() => (drag.current = null)}
        className="flex h-11 shrink-0 cursor-move touch-none items-center gap-2 border-b border-border bg-surface pr-2 pl-4 text-[13.5px] font-medium select-none"
      >
        <ChatBubbleIcon size={15} className="shrink-0 text-accent" />
        <span className="shrink-0">{name}</span>
        <span className="truncate text-[12px] font-normal text-text-faint">
          Not added to the chat
        </span>
        <button
          type="button"
          aria-label={`${name} settings`}
          data-tip="System prompt and sampling"
          aria-pressed={settingsOpen}
          onClick={() => setSettingsOpen(!settingsOpen)}
          className="ml-auto flex size-8 shrink-0 items-center justify-center rounded-lg text-text-muted hover:bg-surface-2 hover:text-text"
        >
          <SlidersIcon size={15} />
        </button>
        <button
          type="button"
          aria-label={`Close ${name.toLowerCase()}`}
          data-tip="Close (Esc)"
          onClick={dismiss}
          className="flex size-8 shrink-0 items-center justify-center rounded-lg text-text-muted hover:bg-surface-2 hover:text-text"
        >
          <XIcon size={15} />
        </button>
      </div>
      {settingsOpen && (
        <ChatSettingsPanel about={side.main} onClose={() => setSettingsOpen(false)} />
      )}
      <div ref={scrollRef} onScroll={onScroll} className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
        <div className="flex flex-col gap-5 text-[14.5px] [--reply-size:15px]">
          {quote ? (
            <blockquote
              aria-label="Selected text"
              className="max-h-32 shrink-0 overflow-y-auto border-l-2 border-accent pl-3 text-[13px] leading-relaxed break-words whitespace-pre-wrap text-text-muted"
            >
              {quote}
            </blockquote>
          ) : (
            <p className="line-clamp-2 shrink-0 text-[12.5px] leading-relaxed break-words text-text-faint">
              {replyStart ? `Goes on from: ${replyStart}` : "Goes on from this reply"}
            </p>
          )}
          <Thread path={path} before={before} selection={ready ? selection : null} onAct={stick} />
        </div>
      </div>
      <div className="shrink-0 p-3 pt-1">
        <ChatComposer
          selection={selection}
          loadingModels={isLoading}
          onAct={stick}
          allowed={allowed}
          about={side.main}
          placeholder={
            path.length
              ? "Ask a follow-up"
              : quote
                ? "Ask about the selected text"
                : "Go on from this reply"
          }
        />
      </div>
    </div>
  );
}
