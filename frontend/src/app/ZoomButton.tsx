import { useEffect, useState } from "react";
import { getZoom, resetZoom } from "@/lib/desktop";
import { MOD } from "./shortcuts";

/** The desktop window's zoom level, while it isn't 100%. Click to reset it. */
export function ZoomButton() {
  const [zoom, setZoom] = useState<number | null>(null);

  useEffect(() => {
    let timer: number | undefined;
    let gone = false;
    const read = () => {
      getZoom()
        .then((z) => {
          if (!gone) setZoom(z);
        })
        .catch(() => {});
    };
    // Zooming changes the page's size in CSS pixels, so it always sends a resize.
    const onResize = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(read, 100);
    };
    read();
    window.addEventListener("resize", onResize);
    window.addEventListener("pywebviewready", read);
    return () => {
      gone = true;
      window.clearTimeout(timer);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("pywebviewready", read);
    };
  }, []);

  const percent = zoom === null ? 100 : Math.round(zoom * 100);
  if (percent === 100) return null;
  return (
    <button
      type="button"
      aria-label={`Zoom ${percent}%, reset to 100%`}
      data-tip={`Reset zoom to 100% (${MOD}+0)`}
      onClick={() => void resetZoom().then(setZoom, () => {})}
      className="h-8 shrink-0 rounded-lg px-2 text-[12px] text-text-muted tabular-nums hover:bg-surface hover:text-text"
    >
      {percent}%
    </button>
  );
}
