import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

/*
 * The app's tooltips. An element with `data-tip="…"` gets one, in place of the browser's
 * `title` box; `data-tip-side="right" | "left" | "bottom"` places it (default: above, or below
 * if there's no room). A line "label⇥value" (with a tab) becomes a row with the value at the
 * right. One <TooltipLayer /> at the root shows them all.
 *
 * `title` stays only where the text comes from the model (links in a reply). An element whose
 * tooltip was its only name needs an `aria-label`; the layer adds `aria-describedby` while the
 * tooltip shows, so screen readers still read it.
 */

const DELAY = 400; // ms before it shows on hover
const QUICK = 300; // ms after one hides during which the next shows at once
const GAP = 6; // px between the element and the tooltip
const MARGIN = 8; // px kept from the window's edges

type Side = "top" | "bottom" | "left" | "right";

interface Shown {
  el: HTMLElement;
  text: string;
  side: Side;
}

const tipOf = (target: EventTarget | null): HTMLElement | null =>
  target instanceof Element ? target.closest<HTMLElement>("[data-tip]") : null;

function read(el: HTMLElement): Shown | null {
  const text = el.dataset.tip?.trim();
  if (!text) return null;
  const side = el.dataset.tipSide;
  return {
    el,
    text,
    side: side === "bottom" || side === "left" || side === "right" ? side : "top",
  };
}

export function TooltipLayer() {
  const id = useId();
  const [shown, setShown] = useState<Shown | null>(null);

  useEffect(() => {
    let timer: number | undefined;
    let current: HTMLElement | null = null; // the element the pointer or focus is on
    let lastSeen = 0;
    let visible = false;

    const show = (el: HTMLElement) => {
      const s = read(el);
      visible = !!s;
      setShown(s);
    };
    const hide = () => {
      window.clearTimeout(timer);
      current = null;
      if (visible) lastSeen = Date.now();
      visible = false;
      setShown(null);
    };
    const schedule = (el: HTMLElement, now: boolean) => {
      window.clearTimeout(timer);
      current = el;
      if (now || Date.now() - lastSeen < QUICK) show(el);
      else timer = window.setTimeout(() => current === el && el.isConnected && show(el), DELAY);
    };

    const onOver = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      const el = tipOf(e.target);
      if (el === current) return;
      if (el) schedule(el, visible);
      else hide();
    };
    const onFocus = (e: FocusEvent) => {
      const el = tipOf(e.target);
      if (el && el === e.target && el.matches(":focus-visible")) schedule(el, true);
    };
    const onBlur = (e: FocusEvent) => {
      if (tipOf(e.target) === current) hide();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && visible) hide();
    };
    const onLeave = (e: PointerEvent) => {
      if (!e.relatedTarget) hide(); // out of the window
    };

    document.addEventListener("pointerover", onOver);
    document.addEventListener("pointerout", onLeave);
    document.addEventListener("pointerdown", hide, true);
    document.addEventListener("focusin", onFocus);
    document.addEventListener("focusout", onBlur);
    document.addEventListener("keydown", onKey, true);
    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
    window.addEventListener("blur", hide);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("pointerover", onOver);
      document.removeEventListener("pointerout", onLeave);
      document.removeEventListener("pointerdown", hide, true);
      document.removeEventListener("focusin", onFocus);
      document.removeEventListener("focusout", onBlur);
      document.removeEventListener("keydown", onKey, true);
      window.removeEventListener("scroll", hide, true);
      window.removeEventListener("resize", hide);
      window.removeEventListener("blur", hide);
    };
  }, []);

  // Tie the tooltip to its element for screen readers, and drop it if the element goes away
  // (a menu that closed) or its text changes ("Copy" → "Copied").
  useEffect(() => {
    if (!shown) return;
    const { el } = shown;
    const before = el.getAttribute("aria-describedby");
    el.setAttribute("aria-describedby", before ? `${before} ${id}` : id);
    let frame = 0;
    const watch = () => {
      if (!el.isConnected) return setShown(null);
      const text = el.dataset.tip?.trim();
      if (text !== shown.text) return setShown(text ? { ...shown, text } : null);
      frame = requestAnimationFrame(watch);
    };
    frame = requestAnimationFrame(watch);
    return () => {
      cancelAnimationFrame(frame);
      if (before === null) el.removeAttribute("aria-describedby");
      else el.setAttribute("aria-describedby", before);
    };
  }, [shown, id]);

  return shown ? <Bubble id={id} {...shown} /> : null;
}

function place(side: Side, r: DOMRect, w: number, h: number): { left: number; top: number } {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  let s = side;
  if (s === "top" && r.top - GAP - h < MARGIN) s = "bottom";
  else if (s === "bottom" && r.bottom + GAP + h > vh - MARGIN) s = "top";
  else if (s === "right" && r.right + GAP + w > vw - MARGIN) s = "left";
  else if (s === "left" && r.left - GAP - w < MARGIN) s = "right";
  let left: number;
  let top: number;
  if (s === "top" || s === "bottom") {
    left = r.left + r.width / 2 - w / 2;
    top = s === "top" ? r.top - GAP - h : r.bottom + GAP;
  } else {
    left = s === "right" ? r.right + GAP : r.left - GAP - w;
    top = r.top + r.height / 2 - h / 2;
  }
  return {
    left: Math.min(Math.max(MARGIN, left), vw - MARGIN - w),
    top: Math.min(Math.max(MARGIN, top), vh - MARGIN - h),
  };
}

function Line({ line }: { line: string }) {
  const [label, value] = line.split("\t");
  if (value === undefined) return <div className="mb-1">{line}</div>;
  return (
    <div className="flex justify-between gap-6 text-text-muted">
      <span>{label} </span>
      <span className="tabular-nums">{value}</span>
    </div>
  );
}

function Bubble({ id, el, text, side }: Shown & { id: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  useLayoutEffect(() => {
    const box = ref.current?.getBoundingClientRect();
    if (box) setPos(place(side, el.getBoundingClientRect(), box.width, box.height));
  }, [el, text, side]);

  const long = text.length > 60;
  return createPortal(
    <div
      ref={ref}
      id={id}
      role="tooltip"
      style={pos ?? { left: 0, top: 0, visibility: "hidden" }}
      className={`tooltip pointer-events-none fixed z-[100] w-max rounded-lg border border-border bg-surface-2 whitespace-pre-line text-text-soft shadow-[0_10px_28px_rgba(0,0,0,0.35)] ${
        long
          ? "max-w-[300px] px-3 py-2 text-[12.5px] leading-snug"
          : "max-w-[260px] px-2 py-1 text-[12px] leading-tight"
      }`}
    >
      {text.includes("\t") ? text.split("\n").map((line, i) => <Line key={i} line={line} />) : text}
    </div>,
    document.body,
  );
}
