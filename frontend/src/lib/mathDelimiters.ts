/**
 * Many local models write LaTeX as `\( … \)` and `\[ … \]`, which remark-math doesn't parse.
 * Rewrite them to `$ … $` and `$$ … $$`, leaving code spans and fenced blocks alone.
 */
export function normalizeMathDelimiters(md: string): string {
  if (!md.includes("\\(") && !md.includes("\\[")) return md;
  // Split into code (fences, inline code) and prose; only touch prose.
  const parts = md.split(/(```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`)/g);
  return parts
    .map((part, i) =>
      i % 2 === 1
        ? part
        : part
            .replace(/\\\[([\s\S]+?)\\\]/g, (_, m: string) => `$$${m}$$`)
            .replace(/\\\(([\s\S]+?)\\\)/g, (_, m: string) => `$${m.trim()}$`),
    )
    .join("");
}
