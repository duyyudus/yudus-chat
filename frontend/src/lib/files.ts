/** Files picked, dropped or pasted into the composer, made ready to upload. */

export const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];
/** Images larger than this on their longest side are scaled down before upload. */
export const MAX_IMAGE_SIDE = 2048;
export const MAX_IMAGE_BYTES = 20 * 1024 * 1024;
export const MAX_TEXT_BYTES = 2 * 1024 * 1024;
export const MAX_FILES = 10;

export interface PendingFile {
  /** Client-side key while it sits in the composer. */
  key: string;
  name: string;
  mime: string;
  size: number;
  /** Base64, as the upload endpoint takes it. */
  data: string;
  /** Object URL for image thumbnails. */
  previewUrl?: string;
  isImage: boolean;
}

export class FileError extends Error {}

export function toBase64(bytes: Uint8Array): string {
  let bin = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    bin += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(bin);
}

/** A text file has no NUL bytes and decodes as UTF-8. */
export function looksLikeText(bytes: Uint8Array): boolean {
  if (bytes.subarray(0, 8192).includes(0)) return false;
  try {
    new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    return true;
  } catch {
    return false;
  }
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

async function scaleDown(file: File): Promise<Blob> {
  if (file.type === "image/gif" || typeof createImageBitmap !== "function") return file;
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    return file;
  }
  const side = Math.max(bitmap.width, bitmap.height);
  if (side <= MAX_IMAGE_SIDE) {
    bitmap.close();
    return file;
  }
  const scale = MAX_IMAGE_SIDE / side;
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d")?.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  const type = file.type === "image/png" ? "image/png" : "image/jpeg";
  return new Promise((resolve) => canvas.toBlob((b) => resolve(b ?? file), type, 0.9));
}

/** Read a file for upload. Throws FileError with a message for the user. */
export async function prepareFile(file: File): Promise<PendingFile> {
  const key = crypto.randomUUID();
  const name = file.name || (file.type.startsWith("image/") ? "pasted-image.png" : "file.txt");
  if (file.type.startsWith("image/")) {
    if (!IMAGE_TYPES.includes(file.type)) {
      throw new FileError(`${name}: images must be PNG, JPEG, WebP or GIF`);
    }
    const blob = await scaleDown(file);
    if (blob.size > MAX_IMAGE_BYTES) throw new FileError(`${name}: images can be up to 20 MB`);
    const bytes = new Uint8Array(await blob.arrayBuffer());
    return {
      key,
      name,
      mime: blob.type || file.type,
      size: bytes.length,
      data: toBase64(bytes),
      previewUrl: URL.createObjectURL(blob),
      isImage: true,
    };
  }
  if (file.size > MAX_TEXT_BYTES) throw new FileError(`${name}: text files can be up to 2 MB`);
  const bytes = new Uint8Array(await file.arrayBuffer());
  if (!looksLikeText(bytes)) {
    throw new FileError(`${name}: only images and text files can be attached`);
  }
  return {
    key,
    name,
    mime: "text/plain",
    size: bytes.length,
    data: toBase64(bytes),
    isImage: false,
  };
}
