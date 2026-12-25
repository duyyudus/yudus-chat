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

/**
 * One image over the whole window. Esc, the button and a click beside the image close it. One
 * that had to be made smaller to fit (a tall flowchart) can be seen at its own size, to scroll.
 */
function Viewer({ src, name, onClose }: { src: string; name: string; onClose: () => void }) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const [shrunk, setShrunk] = useState(false);
  // At its own size, around this point of it (0 to 1 each way).
  const [full, setFull] = useState<{ x: number; y: number } | null>(null);
  const measure = () => {
    const img = imgRef.current;
    if (img)
      setShrunk(img.naturalWidth > img.clientWidth + 1 || img.naturalHeight > img.clientHeight + 1);
  };
  useLayoutEffect(() => {
    if (full) return;
    measure(); // the window may have changed meanwhile
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [full]);
  useLayoutEffect(() => {
    const box = scrollRef.current;
    const img = imgRef.current;
    if (!full || !box || !img) return;
    box.scrollLeft = img.offsetLeft + full.x * img.offsetWidth - box.clientWidth / 2;
    box.scrollTop = img.offsetTop + full.y * img.offsetHeight - box.clientHeight / 2;
  }, [full]);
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
        className={`flex h-full p-14 ${full ? "overflow-auto" : ""}`}
        onClick={(e) => {
          if (e.target === e.currentTarget) onClose();
        }}
      >
        <img
          ref={imgRef}
          src={src}
          alt={name}
          onLoad={measure}
          onClick={(e) => {
            if (full) return setFull(null);
            if (!shrunk) return;
            const at = e.currentTarget.getBoundingClientRect();
            setFull({
              x: (e.clientX - at.left) / at.width,
              y: (e.clientY - at.top) / at.height,
            });
          }}
          className={`m-auto rounded-lg bg-white ${
            full
              ? "max-w-none shrink-0 cursor-zoom-out"
              : `max-h-full max-w-full ${shrunk ? "cursor-zoom-in" : ""}`
          }`}
        />
      </div>
      <div className="absolute top-3 right-5 flex gap-2">
        {(shrunk || full) && (
          <button
            type="button"
            aria-label="Actual size"
            aria-pressed={!!full}
            data-tip={full ? "Fit to window" : "Actual size"}
            onClick={() => setFull(full ? null : { x: 0.5, y: 0 })}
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
