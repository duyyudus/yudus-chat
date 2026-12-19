/**
 * `$…$` and `$$…$$` for the Markdown parser, told apart from money. On its own the math syntax
 * pairs any two dollar signs, so "from $5 to $10" turns into a formula.
 */

import { mathFromMarkdown } from "mdast-util-math";
import { math } from "micromark-extension-math";
import type { Plugin } from "unified";

type Extension = ReturnType<typeof math>;
type Construct = Exclude<NonNullable<NonNullable<Extension["text"]>[number]>, unknown[]>;

const DOLLAR = 36;

/**
 * Pandoc's rule: no space just inside either `$`, and no digit right after the closing one.
 * Models also write `$ x $`: that counts when both sides are padded and no word or number follows.
 */
function isInlineMath(inner: string, next: string): boolean {
  const opens = /^\S/.test(inner);
  const closes = /\S$/.test(inner);
  if (opens && closes) return !/^\d/.test(next);
  if (opens || closes || /^[\p{L}\p{N}]/u.test(next)) return false;
  // "$ 5 and $ 6": an amount, then a word.
  return !/^\s+\d\S*\s+\p{L}{2,}\s/u.test(inner);
}

/** The micromark extension: the stock one, but a `$…$` that reads as money stays text. */
export function mathSyntax(): Extension {
  const extension = math({ singleDollarTextMath: true });
  const stock = extension.text![DOLLAR] as Construct;
  const text: Construct = {
    ...stock,
    tokenize(effects, ok, nok) {
      const start = this.now();
      return stock.tokenize.call(
        this,
        effects,
        (code) => {
          const source = this.sliceSerialize({ start, end: this.now() });
          if (source.startsWith("$$")) return ok(code);
          const next = code !== null && code >= 0 ? String.fromCodePoint(code) : "";
          return isInlineMath(source.slice(1, -1), next) ? ok(code) : nok(code);
        },
        nok,
      );
    },
  };
  return { ...extension, text: { [DOLLAR]: text } };
}

/** The same as a remark plugin. */
export const remarkMathSyntax: Plugin = function remarkMathSyntax() {
  const data = this.data() as Record<string, unknown[] | undefined>;
  (data.micromarkExtensions ??= []).push(mathSyntax());
  (data.fromMarkdownExtensions ??= []).push(mathFromMarkdown());
};
