/** What is in a message box, and the files on their way into it. It is kept in the chat's store
 *  (store.ts), as the box itself moves on the page while a file is read. */

import { FileError, MAX_FILES, type PendingFile, prepareFile } from "@/lib/files";
import { NoAnswer, within } from "@/lib/within";

/** How long reading a file may take. */
const READ_LIMIT = 120_000;

export interface Typed {
  text: string;
  files: PendingFile[];
  /** Files still being read: a document takes a moment. The message can't be sent until then. */
  reading: { key: string; name: string; stop: () => void }[];
  /** The files picked in this box, by key, in the order they were picked. */
  order: string[];
  /** Why the last ones couldn't be attached. */
  fileErr: string | null;
}

export const nothing = (text = ""): Typed => ({
  text,
  files: [],
  reading: [],
  order: [],
  fileErr: null,
});

/** In the order they were picked, whichever was read first. Those that were given back with a
 *  message aren't in `order`: they come first, as they were. */
const inOrder = (files: PendingFile[], order: string[]) =>
  [...files].sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));

/** How many files are too many. A message that comes back can bring more than fit. */
export const tooMany = (t: Typed) => Math.max(0, t.files.length + t.reading.length - MAX_FILES);

/** Whether it can be sent as it is. */
export const isReady = (t: Typed) =>
  t.reading.length === 0 && !tooMany(t) && (t.text.trim().length > 0 || t.files.length > 0);

/** Changes the box the files were picked in; does nothing once the user has left that. */
export type Change = (change: (typed: Typed) => Typed) => void;

/** Take a file out, also while it is read: then the next one is read. */
export function takeFile(typed: Typed, key: string, change: Change) {
  typed.reading.find((r) => r.key === key)?.stop();
  change((cur) => ({
    ...cur,
    files: cur.files.filter((f) => f.key !== key),
    reading: cur.reading.filter((r) => r.key !== key),
  }));
}

/** Read files into the box they were picked in. One that is taken out meanwhile stays out. */
export async function attach(
  list: File[],
  change: Change,
  vision: boolean | null = null,
  prepare: typeof prepareFile = prepareFile,
): Promise<void> {
  const all = list.map((file) => ({
    file,
    key: crypto.randomUUID(),
    name: file.name || "file",
    quit: new AbortController(),
  }));
  change((cur) =>
    cur.files.length + cur.reading.length + all.length > MAX_FILES
      ? { ...cur, fileErr: `Up to ${MAX_FILES} files per message` }
      : {
          ...cur,
          reading: [
            ...cur.reading,
            ...all.map(({ key, name, quit }) => ({ key, name, stop: () => quit.abort() })),
          ],
          order: [...cur.order, ...all.map(({ key }) => key)],
          fileErr: null,
        },
  );
  for (const { file, key, name, quit } of all) {
    let wanted = false;
    change((cur) => {
      wanted = cur.reading.some((r) => r.key === key);
      return cur;
    });
    if (!wanted) continue;
    let ready: PendingFile[] = [];
    let error: string | null = null;
    if (vision === false && file.type.startsWith("image/")) {
      error = "This model doesn't take images (Settings › Models can change that)";
    } else {
      try {
        const read = (signal: AbortSignal) => prepare(file, vision, signal);
        ready = [{ ...(await within(READ_LIMIT, read, quit.signal)), key }];
      } catch (e) {
        if (quit.signal.aborted) continue;
        const why = e instanceof NoAnswer ? "reading it took too long" : "couldn't read the file";
        error = e instanceof FileError ? e.message : `${name}: ${why}`;
      }
    }
    change((cur) =>
      cur.reading.some((r) => r.key === key)
        ? {
            ...cur,
            files: inOrder([...cur.files, ...ready], cur.order),
            reading: cur.reading.filter((r) => r.key !== key),
            fileErr: error ?? cur.fileErr,
          }
        : cur,
    );
  }
}
