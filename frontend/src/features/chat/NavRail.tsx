/** At the left of the chat: a tick for each of the user's messages, to see and go to any of them. */

import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { BookmarkIcon } from "@/components/icons";
import { useChat, type Msg } from "./store";
import { previewOf, replyStart, turnsOf, turnTitle, type Turn } from "./turns";

/** Widths of the ticks by how far they are from the one pointed at, in px. */
const WIDTHS = [28, 22, 16, 11];
const WIDTH = 7;
const WIDTH_MARKED = 12;
const WIDTH_MARKED_CURRENT = 16;
/** How long the card stays once the pointer has left, in ms. */
const LINGER = 150;

/** The turn that is being read: the last one that starts in the upper part of the chat. */
function turnInView(area: HTMLElement, ids: string[]): number {
  if (area.scrollHeight - area.scrollTop - area.clientHeight < 8) return ids.length - 1;
  const index = new Map(ids.map((id, i) => [id, i]));
  const line = area.getBoundingClientRect().top + area.clientHeight * 0.3;
  let found = 0;
  for (const el of area.querySelectorAll<HTMLElement>("[data-message-id]")) {
    const i = index.get(el.dataset.messageId!);
    if (i === undefined) continue;
    if (el.getBoundingClientRect().top > line) break;
    found = i;
  }
  return found;
}

export function NavRail({
  path,
  scrollRef,
  jumpTo,
}: {
  path: Msg[];
  scrollRef: RefObject<HTMLDivElement | null>;
  jumpTo: (message: Element, smooth: boolean) => void;
}) {
  const turns = useMemo(() => turnsOf(path), [path]);
  const ids = turns.map((t) => t.user.id).join(" ");
  const [current, setCurrent] = useState(0);
  /** The tick whose card shows, and how far down the rail it is. */
  const [at, setAt] = useState<{ index: number; y: number } | null>(null);
  /** The tick that has the focus: the arrows go on from it. */
  const [focused, setFocused] = useState<number | null>(null);
  // More or fewer ticks: they have moved, or the one pointed at is gone.
  const [count, setCount] = useState(turns.length);
  if (count !== turns.length) {
    setCount(turns.length);
    setAt(null);
    if (turns.length < 2 || (focused ?? 0) >= turns.length) setFocused(null);
  }
  const list = useRef<HTMLDivElement>(null);
  /** Where the pointer is over the ticks, unless the keys are used. */
  const pointer = useRef<{ x: number; y: number } | null>(null);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => {
    const area = scrollRef.current;
    const inner = area?.firstElementChild;
    if (!area || !inner) return;
    const all = ids.split(" ");
    const look = () => {
      if (area.clientHeight) setCurrent(turnInView(area, all));
    };
    // Also looks once at the start.
    const observer = new ResizeObserver(look);
    observer.observe(inner);
    observer.observe(area);
    area.addEventListener("scroll", look, { passive: true });
    return () => {
      observer.disconnect();
      area.removeEventListener("scroll", look);
    };
  }, [ids, scrollRef]);

  // A rail too long for the window scrolls along with the chat, but not under the pointer.
  const pointing = at !== null;
  useEffect(() => {
    const box = list.current;
    const tick = box?.children[current];
    if (!box || pointing || !(tick instanceof HTMLElement)) return;
    // Also places it once at the start, and again when the window changes size.
    const observer = new ResizeObserver(() => {
      if (pointer.current) return; // over the space at an end, without a card
      box.scrollTop = tick.offsetTop - box.clientHeight / 2;
    });
    observer.observe(box);
    return () => observer.disconnect();
  }, [current, pointing, turns.length]);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  if (turns.length < 2) return null;

  const show = (index: number, tick: HTMLElement) => {
    window.clearTimeout(timer.current);
    const rail = tick.closest("[data-rail]")!.getBoundingClientRect();
    const box = tick.getBoundingClientRect();
    setAt({ index, y: box.top + box.height / 2 - rail.top });
  };
  const hide = () => {
    window.clearTimeout(timer.current);
    setAt(null);
  };
  const go = (turn: Turn) => {
    const message = scrollRef.current?.querySelector(
      `[data-message-id="${CSS.escape(turn.user.id)}"]`,
    );
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    // At once during a reply: as it grows, the chat would be pulled back to the bottom.
    if (message) jumpTo(message, !still && !useChat.getState().streaming);
  };
  const shown = at && turns[at.index];
  // One tick takes the Tab key.
  const tabStop = Math.min(focused ?? current, turns.length - 1);

  return (
    <div
      data-rail
      onPointerEnter={() => window.clearTimeout(timer.current)}
      onPointerLeave={() => {
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => setAt(null), LINGER);
      }}
      onBlur={(e) => {
        if (e.currentTarget.contains(e.relatedTarget)) return;
        setFocused(null);
        hide();
      }}
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !at) return;
        e.preventDefault();
        // From the card's button, which goes away: back to the tick. Its focus shows the card.
        const tick = list.current?.children[at.index];
        if (tick instanceof HTMLElement && !list.current!.contains(e.target as Node)) tick.focus();
        hide();
      }}
      className="pointer-events-none absolute inset-x-0 top-[72px] bottom-48 flex flex-col justify-center"
    >
      <div
        ref={list}
        role="toolbar"
        aria-label="Your messages in this chat"
        aria-orientation="vertical"
        onPointerMove={(e) => {
          pointer.current = { x: e.clientX, y: e.clientY };
        }}
        onPointerLeave={() => {
          pointer.current = null;
        }}
        onKeyDown={(e) => {
          pointer.current = null;
          const to = {
            ArrowUp: tabStop - 1,
            ArrowDown: tabStop + 1,
            Home: 0,
            End: turns.length - 1,
          }[e.key];
          if (to === undefined) return;
          e.preventDefault();
          const tick = e.currentTarget.children[to];
          if (tick instanceof HTMLElement) tick.focus();
        }}
        // The card goes to the tick that is under the pointer now, or stays at its own.
        onScroll={(e) => {
          if (!at) return;
          const ticks = [...e.currentTarget.children];
          let index = at.index;
          if (pointer.current) {
            const { x, y } = pointer.current;
            index = ticks.indexOf(document.elementFromPoint(x, y)?.closest("button") as Element);
            if (index < 0) return hide(); // over the space at an end
          }
          const tick = ticks[index];
          if (tick instanceof HTMLElement) show(index, tick);
        }}
        // The space at the ends keeps the first and the last tick out of the fade. It takes the
        // pointer, which hasn't left the rail when that is scrolled under it.
        className="relative w-10 overflow-x-hidden overflow-y-auto scroll-py-5 overscroll-contain before:pointer-events-auto before:block before:h-5 before:w-6 after:pointer-events-auto after:block after:h-5 after:w-6 [mask-image:linear-gradient(transparent,#000_20px,#000_calc(100%-20px),transparent)] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        {turns.map((turn, i) => {
          const marked = !!turn.user.bookmarked;
          const active = i === (at?.index ?? current);
          const markedWidth = active ? WIDTH_MARKED_CURRENT : WIDTH_MARKED;
          const width = (at && WIDTHS[Math.abs(i - at.index)]) ?? (marked ? markedWidth : WIDTH);
          const color = marked
            ? active
              ? "bg-accent"
              : "bg-accent/60"
            : active
              ? "bg-text"
              : "bg-text-faint/50";
          return (
            <button
              key={i}
              type="button"
              tabIndex={i === tabStop ? 0 : -1}
              aria-label={`Go to: ${turnTitle(turn)}${marked ? " (bookmarked)" : ""}`}
              aria-current={i === current ? "true" : undefined}
              onPointerEnter={(e) => show(i, e.currentTarget)}
              onFocus={(e) => {
                setFocused(i);
                // A click shows it by pointing; for a key, where the browser has scrolled to.
                if (e.currentTarget.matches(":focus-visible")) show(i, e.currentTarget);
              }}
              onClick={() => go(turn)}
              className="group pointer-events-auto flex h-[11px] w-6 items-center pl-1.5 outline-none"
            >
              <span
                style={{ width }}
                className={`h-[3px] shrink-0 rounded-full group-focus-visible:[outline:2px_solid_var(--color-control,var(--color-accent))] group-focus-visible:[outline-offset:1px] transition-[width] duration-100 motion-reduce:transition-none ${color}`}
              />
            </button>
          );
        })}
      </div>
      {at && shown && (
        // Reaches the ticks, so that the pointer can go over to it.
        <div
          style={{ top: Math.max(at.y, 50) }}
          className="pointer-events-auto absolute left-6 z-10 w-[366px] max-w-[calc(100%-2rem)] -translate-y-1/2 pl-4"
        >
          <Card key={shown.user.id} turn={shown} onGo={() => go(shown)} />
        </div>
      )}
    </div>
  );
}

function Card({ turn, onGo }: { turn: Turn; onGo: () => void }) {
  const { user, reply } = turn;
  const start = replyStart(turn);
  const said = useMemo(() => previewOf(start), [start]);
  const preview = said || (reply?.status === "streaming" ? "Replying…" : "");
  const [failed, setFailed] = useState(false);
  const marked = !!user.bookmarked;
  const label = marked ? "Remove bookmark" : "Bookmark this message";
  return (
    <div
      data-rail-card
      className="relative rounded-xl border border-border bg-surface shadow-[0_10px_28px_rgba(0,0,0,0.35)]"
    >
      {/* The tick does the same for the keyboard. */}
      <button
        type="button"
        tabIndex={-1}
        onClick={onGo}
        className="block w-full px-3 py-2.5 text-left"
      >
        <span className="block truncate pr-7 text-[13.5px] font-medium text-text">
          {turnTitle(turn)}
        </span>
        {preview && (
          <span className="mt-1 line-clamp-3 text-[13px] leading-normal break-words text-text-muted">
            {preview}
          </span>
        )}
        {failed && (
          <span role="alert" className="mt-1 block text-[12px] text-danger">
            The bookmark couldn't be saved
          </span>
        )}
      </button>
      {/* One that is still being sent has no id on the backend yet. */}
      {!user.id.startsWith("tmp-") && (
        <button
          type="button"
          aria-label={label}
          aria-pressed={marked}
          data-tip={label}
          onClick={() => {
            setFailed(false);
            useChat
              .getState()
              .bookmark(user.id, !marked)
              .catch(() => setFailed(true));
          }}
          className={`absolute top-1.5 right-1.5 flex size-7 items-center justify-center rounded-lg hover:bg-surface-2 ${
            marked ? "text-accent" : "text-text-faint hover:text-text"
          }`}
        >
          <BookmarkIcon size={15} filled={marked} />
        </button>
      )}
    </div>
  );
}
