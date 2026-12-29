/**
 * The desktop window (pywebview) adds `window.pywebview.api`, used for file dialogs,
 * the taskbar button and the zoom level.
 * Everything else goes over HTTP, so a browser tab runs the same code without it.
 */

interface DesktopApi {
  save_text(filename: string, text: string): Promise<string | null>;
  save_url(filename: string, urlPath: string): Promise<string | null>;
  pick_folder?(start: string): Promise<string | null>;
  pick_file?(start: string): Promise<string | null>;
  attention?(): Promise<void>;
  zoom?(): Promise<number | null>;
  reset_zoom?(): Promise<number | null>;
  step_zoom?(up: boolean): Promise<number | null>;
}

declare global {
  interface Window {
    pywebview?: { api?: Partial<DesktopApi> };
  }
}

function desktopApi(): DesktopApi | null {
  const api = window.pywebview?.api;
  return api?.save_text && api.save_url ? (api as DesktopApi) : null;
}

export const isDesktop = () => desktopApi() !== null;

/** Whether a folder dialog is there (the desktop window); a browser tab can't give paths. */
export const canPickFolder = () => !!desktopApi()?.pick_folder;

/** Ask for a folder, starting at `start`; null if cancelled or there's no dialog. */
export async function pickFolder(start = ""): Promise<string | null> {
  return (await desktopApi()?.pick_folder?.(start)) ?? null;
}

/** Whether a file dialog is there, which gives a file's path (the desktop window). */
export const canPickFile = () => !!desktopApi()?.pick_file;

/** Ask for a file, starting in the folder `start`; null if cancelled or there's no dialog. */
export async function pickFile(start = ""): Promise<string | null> {
  return (await desktopApi()?.pick_file?.(start)) ?? null;
}

/** Flash the window's taskbar button until it is brought to the front (desktop window only). */
export function flashTaskbar() {
  void desktopApi()
    ?.attention?.()
    .catch(() => {});
}

/** The window's zoom factor (1 is 100%); null in a browser tab, which shows its own. */
export async function getZoom(): Promise<number | null> {
  return (await desktopApi()?.zoom?.()) ?? null;
}

export async function resetZoom(): Promise<number | null> {
  return (await desktopApi()?.reset_zoom?.()) ?? null;
}

/**
 * Zoom the desktop window in, out or back to 100%. False in a browser tab, whose own keys do it:
 * the desktop window has them turned off.
 */
export function zoomWindow(to: "in" | "out" | "reset"): boolean {
  const api = desktopApi();
  if (!api?.step_zoom || !api.reset_zoom) return false;
  const done = to === "reset" ? api.reset_zoom() : api.step_zoom(to === "in");
  void done.catch(() => {});
  return true;
}

function downloadBlob(filename: string, blob: Blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Save text as a file: a save dialog in the desktop window, a download in a browser. */
export async function saveText(filename: string, text: string, mime = "text/plain") {
  const api = desktopApi();
  if (api) {
    await api.save_text(filename, text);
    return;
  }
  downloadBlob(filename, new Blob([text], { type: `${mime};charset=utf-8` }));
}

/**
 * Save one of the app's own `/api/` URLs as a file. In the desktop window the backend writes
 * it straight to the chosen path, so large backups don't pass through the page.
 */
export async function saveUrl(filename: string, urlPath: string, fetchBlob: () => Promise<Blob>) {
  const api = desktopApi();
  if (api) {
    await api.save_url(filename, urlPath);
    return;
  }
  downloadBlob(filename, await fetchBlob());
}

/**
 * Links to other sites open in a new tab (the system browser, in the desktop window), so a
 * stray link never replaces the app. Most links already say `target="_blank"`; this catches
 * the rest.
 */
export function keepExternalLinksOut(doc: Document = document) {
  doc.addEventListener(
    "click",
    (e) => {
      if (e.defaultPrevented || e.button !== 0) return;
      const a = (e.target as Element | null)?.closest?.("a[href]");
      if (!(a instanceof HTMLAnchorElement) || a.target || a.hasAttribute("download")) return;
      let url: URL;
      try {
        url = new URL(a.href, doc.baseURI);
      } catch {
        return;
      }
      if (!/^https?:$/.test(url.protocol) || url.origin === window.location.origin) return;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
    },
    true,
  );
}
