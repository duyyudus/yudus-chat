import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Msg } from "./store";

const BOTTOM_SLACK = 80;
const TOP_GAP = 24; // px left above a message that was jumped to

/** Follow the reply while the user is at the bottom; stop following once they scroll up. */
export function useFollowScroll(path: Msg[], chatId: string | null) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [atBottom, setAtBottom] = useState(true);
  const atBottomRef = useRef(true);
  const onScroll = () => {
    const el = scrollRef.current;
    if (!el?.clientHeight) return; // not shown
    const v = el.scrollHeight - el.scrollTop - el.clientHeight < BOTTOM_SLACK;
    atBottomRef.current = v;
    setAtBottom(v);
  };
  const jump = useCallback((smooth: boolean) => {
    const el = scrollRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  }, []);
  /** Bring a message to the top, and stop following unless that is at the bottom. */
  const jumpTo = useCallback((message: Element, smooth: boolean) => {
    const el = scrollRef.current;
    if (!el) return;
    const most = el.scrollHeight - el.clientHeight;
    const at = message.getBoundingClientRect().top - el.getBoundingClientRect().top;
    const top = Math.min(Math.max(0, el.scrollTop + at - TOP_GAP), most);
    atBottomRef.current = most - top < BOTTOM_SLACK;
    el.scrollTo({ top, behavior: smooth ? "smooth" : "auto" });
  }, []);
  /** Follow from here on (the user just sent something). */
  const stick = useCallback(() => {
    atBottomRef.current = true;
  }, []);
  useLayoutEffect(() => {
    if (atBottomRef.current) jump(false);
  }, [path, jump]);
  // Content also grows on its own (code highlighting, tool cards opening): keep following.
  const empty = path.length === 0;
  useEffect(() => {
    const inner = scrollRef.current?.firstElementChild;
    if (!inner || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      if (atBottomRef.current) jump(false);
    });
    ro.observe(inner);
    return () => ro.disconnect();
  }, [empty, chatId, jump]);
  // A newly opened chat starts at the bottom.
  const [shownChat, setShownChat] = useState(chatId);
  if (shownChat !== chatId) {
    setShownChat(chatId);
    setAtBottom(true);
  }
  useLayoutEffect(() => {
    atBottomRef.current = true;
    jump(false);
  }, [chatId, jump]);
  return { scrollRef, onScroll, atBottom, jump, jumpTo, stick };
}
