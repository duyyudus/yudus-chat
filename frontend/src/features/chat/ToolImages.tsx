import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DownloadIcon, SearchIcon, XIcon } from "@/components/icons";
import { toolImageUrl } from "@/lib/api";
import { useThisChat } from "./store";

export interface ToolImage {
  mime_type: string;
  /** Its name in the chat's folder. */
  file?: string;
  /** Base64 instead, in temporary chats: nothing of them is kept on disk. */
  data?: string;
  /** run_python: the file's name. */
  name?: string;
  /** Unique in the conversation: a later call can say that it makes this one again. */
  number?: number;
}

const srcOf = (img: ToolImage, chatId?: string) =>
  img.file && chatId
    ? toolImageUrl(chatId, img.file)
    : `data:${img.mime_type};base64,${img.data ?? ""}`;

function nameOf(img: ToolImage, i: number): string {
  if (img.name) return img.name;
  const ext = img.mime_type.replace(/^image\//, "").replace(/\+.*$/, "");
  return `image-${i + 1}.${ext === "jpeg" ? "jpg" : ext}`;
}

/** How far the wheel zooms in, as a multiple of the image's own size. */
const MAX_ZOOM = 8;

/** A size other than the one that fits, keeping a point of the image at a place on screen. */
interface Zoom {
  /** The image's width in pixels. */
  width: number;
  /** The point of the image, 0 to 1 each way. */
  x: number;
  y: number;
  /** The place in the window. */
  left: number;
  top: number;
}

/**
 * One image over the whole window. Esc, the button and a click beside the image close it. The
 * wheel zooms at the pointer, and dragging moves a zoomed image. One that had to be made smaller
 * to fit (a tall flowchart) can be seen at its own size with a click.
 */
function Viewer({ src, name, onClose }: { src: string; name: string; onClose: () => void }) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const [shrunk, setShrunk] = useState(false);
  const [zoom, setZoom] = useState<Zoom | null>(null);
  const drag = useRef<{ x: number; y: number; moved: boolean } | null>(null);
  const measure = () => {
    const img = imgRef.current;
    if (img)
      setShrunk(img.naturalWidth > img.clientWidth + 1 || img.naturalHeight > img.clientHeight + 1);
  };
  useLayoutEffect(() => {
    if (zoom) return;
    measure(); // the window may have changed meanwhile
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [zoom]);
  useLayoutEffect(() => {
    const box = scrollRef.current;
    const img = imgRef.current;
    if (!zoom || !box || !img) return;
    box.scrollLeft = img.offsetLeft + zoom.x * img.offsetWidth - zoom.left;
    box.scrollTop = img.offsetTop + zoom.y * img.offsetHeight - zoom.top;
  }, [zoom]);
  useEffect(() => {
    const box = scrollRef.current;
    if (!box) return;
    let scrolled = false;
    const onWheel = (e: WheelEvent) => {
      // Sideways (a touchpad, or Shift held) still scrolls.
      if (!e.ctrlKey && (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY))) {
        scrolled = true;
        return;
      }
      e.preventDefault(); // with Ctrl, the window would zoom too
      const img = imgRef.current;
      if (!img?.naturalWidth || !img.naturalHeight) return;
      const { naturalWidth, naturalHeight } = img;
      const pixels = e.deltaY * (e.deltaMode === WheelEvent.DOM_DELTA_LINE ? 33 : 1);
      // A pinch on a touchpad comes as Ctrl and small steps.
      const step = Math.max(-100, Math.min(100, e.ctrlKey ? pixels * 5 : pixels));
      const style = getComputedStyle(box);
      const fit =
        naturalWidth *
        Math.min(
          1,
          (box.offsetWidth - 2 * parseFloat(style.paddingLeft)) / naturalWidth,
          (box.offsetHeight - 2 * parseFloat(style.paddingTop)) / naturalHeight,
        );
      const at = img.getBoundingClientRect();
      const x = (e.clientX - at.left) / at.width;
      const y = (e.clientY - at.top) / at.height;
      const still = !scrolled;
      scrolled = false;
      setZoom((z) => {
        const width = Math.min((z?.width ?? fit) * Math.exp(-step / 500), naturalWidth * MAX_ZOOM);
        if (width <= fit * 1.001) return null;
        // While the image is smaller than the window it stays centered, so the point aimed at
        // slides away from the pointer. Keeping it brings it back once there is room to scroll.
        if (z && still && z.left === e.clientX && z.top === e.clientY) return { ...z, width };
        return { width, x, y, left: e.clientX, top: e.clientY };
      });
    };
    // React's wheel listener is passive: it can't stop the scrolling.
    box.addEventListener("wheel", onWheel, { passive: false });
    return () => box.removeEventListener("wheel", onWheel);
  }, []);
  /** Shows the image at its own size, with this point of it in the middle of the window. */
  const actualSize = (x: number, y: number) => {
    const box = scrollRef.current;
    const img = imgRef.current;
    if (!box || !img) return;
    setZoom({
      width: img.naturalWidth,
      x,
      y,
      left: box.clientWidth / 2,
      top: box.clientHeight / 2,
    });
  };
  useEffect(() => {
    const before = document.activeElement;
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      onClose();
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      if (before instanceof HTMLElement) before.focus({ preventScroll: true });
    };
  }, [onClose]);
  const btn =
    "flex size-9 items-center justify-center rounded-lg bg-surface text-text-soft hover:bg-surface-2 hover:text-text";
  // In the body: a side question's popup would clip it.
  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={name}
      className="fixed inset-0 z-50 bg-black/75"
    >
      <div
        ref={scrollRef}
        className={`flex h-full p-14 ${zoom ? "overflow-auto" : ""}`}
        onClick={(e) => {
          if (e.target === e.currentTarget) onClose();
        }}
      >
        <img
          ref={imgRef}
          src={src}
          alt={name}
          onLoad={measure}
          draggable={!zoom}
          onPointerDown={(e) => {
            drag.current = null;
            // Touch scrolls by itself.
            if (!zoom || e.button !== 0 || e.pointerType === "touch") return;
            e.currentTarget.setPointerCapture(e.pointerId);
            drag.current = { x: e.clientX, y: e.clientY, moved: false };
          }}
          onPointerMove={(e) => {
            const from = drag.current;
            const box = scrollRef.current;
            if (!from || !box || !e.currentTarget.hasPointerCapture(e.pointerId)) return;
            const dx = e.clientX - from.x;
            const dy = e.clientY - from.y;
            if (!from.moved && Math.hypot(dx, dy) < 4) return;
            box.scrollLeft -= dx;
            box.scrollTop -= dy;
            drag.current = { x: e.clientX, y: e.clientY, moved: true };
          }}
          onClick={(e) => {
            if (drag.current?.moved) return; // the end of a drag
            if (zoom) return setZoom(null);
            if (!shrunk) return;
            const at = e.currentTarget.getBoundingClientRect();
            actualSize((e.clientX - at.left) / at.width, (e.clientY - at.top) / at.height);
          }}
          style={zoom ? { width: zoom.width } : undefined}
          className={`m-auto rounded-lg bg-white ${
            zoom
              ? "max-w-none shrink-0 cursor-grab active:cursor-grabbing"
              : `max-h-full max-w-full ${shrunk ? "cursor-zoom-in" : ""}`
          }`}
        />
      </div>
      <div className="absolute top-3 right-5 flex gap-2">
        {(shrunk || zoom) && (
          <button
            type="button"
            aria-label="Actual size"
            aria-pressed={!!zoom}
            data-tip={zoom ? "Fit to window" : "Actual size"}
            onClick={() => (zoom ? setZoom(null) : actualSize(0.5, 0))}
            className={btn}
          >
            <SearchIcon size={17} />
          </button>
        )}
        <a href={src} download={name} aria-label="Save image" data-tip="Save image" className={btn}>
          <DownloadIcon size={17} />
        </a>
        <button
          ref={closeRef}
          type="button"
          aria-label="Close image"
          data-tip="Close"
          onClick={onClose}
          className={btn}
        >
          <XIcon size={17} />
        </button>
      </div>
    </div>,
    document.body,
  );
}

/** Images a tool returned (charts, screenshots). Click one to enlarge or save it. */
export function ToolImages({ images }: { images: ToolImage[] }) {
  const [open, setOpen] = useState<number | null>(null);
  const chatId = useThisChat((s) => s.chat?.id);
  const shown = open === null ? undefined : images[open];
  return (
    <div className="flex flex-col items-start gap-3">
      {images.map((img, i) => (
        <button
          key={i}
          type="button"
          onClick={() => setOpen(i)}
          data-tip="Enlarge"
          className="max-w-full cursor-zoom-in overflow-hidden rounded-xl border border-surface-2 bg-white"
        >
          {/* White: charts saved with a transparent background have dark text. */}
          <img
            src={srcOf(img, chatId)}
            alt={nameOf(img, i)}
            className="block max-h-[460px] max-w-full"
          />
        </button>
      ))}
      {shown && open !== null && (
        <Viewer
          src={srcOf(shown, chatId)}
          name={nameOf(shown, open)}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}
