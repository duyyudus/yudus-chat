import { code } from "@streamdown/code";
import { createMathPlugin } from "@streamdown/math";
import { memo, type AnchorHTMLAttributes } from "react";
// `streamdown/core` leaves out rehype-raw: raw HTML in model output is shown as text.
import { Streamdown } from "streamdown/core";
import "katex/dist/katex.min.css";
import { linkCitations, type Sources } from "@/lib/citations";
import { normalizeMathDelimiters } from "@/lib/mathDelimiters";

// Local models use `$x$` for inline maths far more often than `$` for money.
const plugins = { code, math: createMathPlugin({ singleDollarTextMath: true }) };

/** Links open in a new tab; a link whose text is just a number is a citation chip. */
function Link({ href, title, children }: AnchorHTMLAttributes<HTMLAnchorElement>) {
  const text =
    typeof children === "string" ? children : Array.isArray(children) ? children.join("") : "";
  return (
    <a
      href={href}
      title={title}
      target="_blank"
      rel="noopener noreferrer"
      className={/^\d{1,3}$/.test(text) ? "citation" : undefined}
    >
      {children}
    </a>
  );
}

const components = { a: Link };

interface Props {
  children: string;
  streaming?: boolean;
  /** Search results the reply may cite as `[n]`. */
  sources?: Sources;
}

/** Model output as Markdown: GFM, Shiki code blocks, KaTeX. Safe while half-streamed. */
export const Markdown = memo(function Markdown({ children, streaming = false, sources }: Props) {
  return (
    <Streamdown
      className="markdown"
      plugins={plugins}
      components={components}
      shikiTheme={["github-light", "github-dark"]}
      isAnimating={streaming}
      mode={streaming ? "streaming" : "static"}
      controls={{ code: true, table: true, mermaid: false }}
    >
      {linkCitations(normalizeMathDelimiters(children), sources)}
    </Streamdown>
  );
});
