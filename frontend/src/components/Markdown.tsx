import { code } from "@streamdown/code";
import { createMathPlugin } from "@streamdown/math";
import {
  memo,
  type AnchorHTMLAttributes,
  type ComponentProps,
  type HTMLAttributes,
  type ImgHTMLAttributes,
} from "react";
// `streamdown/core` leaves out rehype-raw: raw HTML in model output is shown as text.
import { Streamdown } from "streamdown/core";
import "katex/dist/katex.min.css";
import { useAppearance, type Palette } from "@/app/appearance";
import { looksLikeFile, useFileLink } from "@/features/preview/store";
import { linkCitations, type Sources } from "@/lib/citations";
import { normalizeMathDelimiters } from "@/lib/mathDelimiters";
import { remarkMathSyntax } from "@/lib/mathSyntax";
import { isFullPath } from "@/lib/paths";
import { CellText, Deleted, Emphasis, Strong, TableCell, TableHead } from "./Table";

// Local models use `$x$` for inline maths, so it has to work next to `$` for money.
const plugins = { code, math: { ...createMathPlugin(), remarkPlugin: remarkMathSyntax } };

/** Colors of code, [light, dark], to go with the color theme. */
const CODE_THEMES: Record<Palette, ComponentProps<typeof Streamdown>["shikiTheme"]> = {
  claude: ["github-light", "github-dark"],
  ayu: ["ayu-light", "ayu-dark"],
};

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
      className={/^\d{1,4}$/.test(text) ? "citation" : undefined}
    >
      <CellText>{children}</CellText>
    </a>
  );
}

/**
 * An image from the web. Models also "embed" files their Python code saved (`chart.png`), which
 * no address leads to: those show below the tool card, so here only the caption is left.
 */
function Image({ src, alt, title }: ImgHTMLAttributes<HTMLImageElement>) {
  if (!src || !/^(https?:|data:)/i.test(src)) return alt ? <em>{alt}</em> : null;
  return <img src={src} alt={alt} title={title} className="my-4 max-w-full rounded-lg" />;
}

/** Inline code; a file name (`site/index.html`) in a chat with a folder opens in the preview. */
function InlineCode({ className, children }: HTMLAttributes<HTMLElement>) {
  const links = useFileLink();
  const style = `rounded bg-muted px-1.5 py-0.5 font-mono text-sm ${className ?? ""}`;
  const text = typeof children === "string" ? children : "";
  // A full path is the same file whatever folder the chat works in.
  const moved = links?.moved && !isFullPath(text.trim()) ? links.moved : undefined;
  if (!links || moved || !looksLikeFile(text)) {
    return (
      <code
        className={style}
        title={looksLikeFile(text) ? moved : undefined}
        data-streamdown="inline-code"
      >
        <CellText>{children}</CellText>
      </code>
    );
  }
  return (
    <code
      role="link"
      tabIndex={0}
      title={`Preview ${text}`}
      onClick={() => links.open(text.trim())}
      onKeyDown={(e) => {
        if (e.key === "Enter") links.open(text.trim());
      }}
      className={`${style} cursor-pointer underline decoration-text-faint decoration-dotted underline-offset-4 hover:text-link hover:decoration-current`}
      data-streamdown="inline-code"
    >
      <CellText>{children}</CellText>
    </code>
  );
}

const components = {
  a: Link,
  img: Image,
  inlineCode: InlineCode,
  strong: Strong,
  em: Emphasis,
  del: Deleted,
  td: TableCell,
  thead: TableHead,
};

interface Props {
  children: string;
  streaming?: boolean;
  /** Search results the reply may cite as `[n]`. */
  sources?: Sources;
}

/** Model output as Markdown: GFM, Shiki code blocks, KaTeX. Safe while half-streamed. */
export const Markdown = memo(function Markdown({ children, streaming = false, sources }: Props) {
  const palette = useAppearance((s) => s.palette);
  return (
    <Streamdown
      className="markdown"
      plugins={plugins}
      components={components}
      shikiTheme={CODE_THEMES[palette]}
      isAnimating={streaming}
      mode={streaming ? "streaming" : "static"}
      controls={{ code: true, table: true, mermaid: false }}
    >
      {linkCitations(normalizeMathDelimiters(children), sources)}
    </Streamdown>
  );
});
