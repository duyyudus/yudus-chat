/** Passages quoted in a message: Markdown's `> ` lines, which models read as such. */

/** `text` with a passage quoted after it, ready for what is said about it. */
export function addQuote(text: string, passage: string): string {
  const quoted = passage
    .trim()
    .replace(/\r\n?/g, "\n")
    .replace(/\n(?:[^\S\n]*\n){2,}/g, "\n\n")
    .split("\n")
    .map((line) => (line.trim() ? `> ${line}` : ">"))
    .join("\n");
  return [text.trimEnd(), quoted].filter(Boolean).join("\n\n") + "\n\n";
}

export interface Part {
  quote: boolean;
  text: string;
}

/** A message's quotes and the text between them. A quote starts the message or follows an empty
 *  line: other lines with `>`, as in the output of `diff`, stay as they are. */
export function splitQuotes(text: string): Part[] {
  const parts: { quote: boolean; lines: string[] }[] = [];
  let before = "";
  for (const line of text.split("\n")) {
    const last = parts.at(-1);
    const quote = /^>(\s|$)/.test(line) && (!!last?.quote || !before.trim());
    const shown = quote ? line.slice(2) : line;
    if (last?.quote === quote) last.lines.push(shown);
    else parts.push({ quote, lines: [shown] });
    before = line;
  }
  if (!parts.some((p) => p.quote)) return [{ quote: false, text }];
  return parts
    .map(({ quote, lines }) => ({
      quote,
      // The empty lines around a quote are only there to set it apart.
      text: lines.join("\n").replace(/^(?:[^\S\n]*\n)+|\s+$/g, ""),
    }))
    .filter((p) => p.text);
}
