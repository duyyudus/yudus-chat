/**
 * `[n]` citations in a reply point at web_search results, a helper's (`task`) included, which the backend numbers across the
 * conversation. They are rewritten to Markdown links before rendering, outside code.
 */

export interface Source {
  n: number;
  title: string;
  url: string;
}

export type Sources = ReadonlyMap<number, Source>;

/** Every search result in these tool rounds, by number. */
export function collectSources(
  rounds: Iterable<{ calls: { name: string; meta?: Record<string, unknown> }[] }>,
  into: Map<number, Source> = new Map(),
): Map<number, Source> {
  for (const r of rounds) {
    for (const c of r.calls) {
      const results = c.meta?.results;
      if ((c.name !== "web_search" && c.name !== "task") || !Array.isArray(results)) continue;
      for (const res of results as Partial<Source>[]) {
        if (typeof res.n === "number" && typeof res.url === "string") {
          into.set(res.n, { n: res.n, title: res.title ?? res.url, url: res.url });
        }
      }
    }
  }
  return into;
}

const CODE = /(```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`)/g;
// [1] or [1, 2] or [1][2] (each bracket separately), not a link `[1](…)` or a definition `[1]:`.
const CITE = /\[(\d{1,4}(?:\s*[,;]\s*\d{1,4})*)\](?![(:])/g;

// A bare `|`, common in page titles, would end the cell when the citation is in a table.
const escapeUrl = (url: string) =>
  url.replace(/[()|\s]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase().padStart(2, "0")}`);

/** Rewrite known `[n]` citations as `[n](url "title")` links. Unknown numbers stay as text. */
export function linkCitations(md: string, sources: Sources | undefined): string {
  if (!sources || sources.size === 0 || !md.includes("[")) return md;
  return md
    .split(CODE)
    .map((part, i) =>
      i % 2 === 1
        ? part
        : part.replace(CITE, (whole, list: string) => {
            const nums = list.split(/\s*[,;]\s*/).map(Number);
            if (!nums.every((n) => sources.has(n))) return whole;
            return nums
              .map((n) => {
                const s = sources.get(n)!;
                const title = s.title.replace(/["\\]/g, "").replaceAll("|", "&#124;");
                return `[${n}](${escapeUrl(s.url)} "${title}")`;
              })
              .join(" ");
          }),
    )
    .join("");
}
