import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DownloadIcon, XIcon } from "@/components/icons";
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

/** One image over the whole window. Esc, the button and a click beside the image close it. */
function Viewer({ src, name, onClose }: { src: string; name: string; onClose: () => void }) {
  const closeRef = useRef<HTMLButtonElement>(null);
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
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-14"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <img src={src} alt={name} className="max-h-full max-w-full rounded-lg bg-white" />
      <div className="absolute top-3 right-3 flex gap-2">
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
