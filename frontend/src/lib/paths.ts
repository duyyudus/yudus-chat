/** The last part of a path: `C:\Users\me\site` → `site`. A drive or `/` stays as it is. */
export function folderName(path: string): string {
  const parts = path.split(/[\\/]+/).filter(Boolean);
  return parts.length > 1 || path.startsWith("/") ? (parts.at(-1) ?? path) : path;
}
