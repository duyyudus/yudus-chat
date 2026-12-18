import { code } from "@streamdown/code";
import { createMathPlugin } from "@streamdown/math";
import { memo } from "react";
// `streamdown/core` leaves out rehype-raw: raw HTML in model output is shown as text.
import { Streamdown } from "streamdown/core";
import "katex/dist/katex.min.css";
import { normalizeMathDelimiters } from "@/lib/mathDelimiters";

// Local models use `$x$` for inline maths far more often than `$` for money.
const plugins = { code, math: createMathPlugin({ singleDollarTextMath: true }) };

interface Props {
  children: string;
  streaming?: boolean;
}

/** Model output as Markdown: GFM, Shiki code blocks, KaTeX. Safe while half-streamed. */
export const Markdown = memo(function Markdown({ children, streaming = false }: Props) {
  return (
    <Streamdown
      className="markdown"
      plugins={plugins}
      shikiTheme={["github-dark", "github-dark"]}
      isAnimating={streaming}
      mode={streaming ? "streaming" : "static"}
      controls={{ code: true, table: true, mermaid: false }}
    >
      {normalizeMathDelimiters(children)}
    </Streamdown>
  );
});
