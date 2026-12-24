/** What is in a message box, and the files on their way into it. It is kept in the chat's store
 *  (store.ts), as the box itself moves on the page while a file is read. */

import { FileError, MAX_FILES, type PendingFile, prepareFile } from "@/lib/files";

export interface Typed {
  text: string;
  files: PendingFile[];
  /** Files still being read: a document takes a moment. The message can't be sent until then. */
  reading: { key: string; name: string }[];
  /** Why the last ones couldn't be attached. */
  fileErr: string | null;
}

export const nothing = (text = ""): Typed => ({ text, files: [], reading: [], fileErr: null });

/** Whether it can be sent as it is. */
export const isReady = (t: Typed) =>
  t.reading.length === 0 && (t.text.trim().length > 0 || t.files.length > 0);

/** Changes the box the files were picked in; does nothing once the user has left that. */
export type Change = (change: (typed: Typed) => Typed) => void;

/** Read files into the box they were picked in. One that is taken out meanwhile stays out. */
export async function attach(
  list: File[],
  change: Change,
  vision: boolean | null = null,
  prepare: typeof prepareFile = prepareFile,
): Promise<void> {
  const all = list.map((file) => ({ file, key: crypto.randomUUID(), name: file.name || "file" }));
  change((cur) =>
    cur.files.length + cur.reading.length + all.length > MAX_FILES
      ? { ...cur, fileErr: `Up to ${MAX_FILES} files per message` }
      : {
          ...cur,
          reading: [...cur.reading, ...all.map(({ key, name }) => ({ key, name }))],
          fileErr: null,
        },
  );
  for (const { file, key, name } of all) {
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
        ready = [await prepare(file, vision)];
      } catch (e) {
        error = e instanceof FileError ? e.message : `${name}: couldn't read the file`;
      }
    }
    change((cur) =>
      cur.reading.some((r) => r.key === key)
        ? {
            ...cur,
            files: [...cur.files, ...ready],
            reading: cur.reading.filter((r) => r.key !== key),
            fileErr: error ?? cur.fileErr,
          }
        : cur,
    );
  }
}
