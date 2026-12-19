/** Markdown → plain text, for "Copy as plain text": what the reply says, without the marks. */

import type { Nodes, PhrasingContent, RootContent } from "mdast";
import { fromMarkdown } from "mdast-util-from-markdown";
import { gfmFromMarkdown } from "mdast-util-gfm";
import { mathFromMarkdown } from "mdast-util-math";
import { gfm } from "micromark-extension-gfm";
import { math } from "micromark-extension-math";
import { normalizeMathDelimiters } from "./mathDelimiters";

const indent = (text: string, by: string) => text.replace(/\n(?=.)/g, `\n${by}`);

const inline = (nodes: PhrasingContent[]) => nodes.map(nodeText).join("");

const blocks = (nodes: RootContent[], gap = "\n\n") =>
  nodes.map(nodeText).filter(Boolean).join(gap);

function nodeText(node: Nodes): string {
  switch (node.type) {
    case "root":
    case "blockquote":
      return blocks(node.children);
    case "paragraph":
    case "heading":
    case "emphasis":
    case "strong":
    case "delete":
    case "linkReference":
      return inline(node.children);
    case "link": {
      const text = inline(node.children);
      const bare = node.url.replace(/^mailto:/, "");
      return !text || text === bare || text === node.url ? bare : `${text} (${node.url})`;
    }
    case "image":
      return node.alt || node.url;
    case "list":
      return node.children
        .map((item, i) => {
          const mark = node.ordered ? `${(node.start ?? 1) + i}. ` : "- ";
          const box = item.checked == null ? "" : item.checked ? "[x] " : "[ ] ";
          const text = blocks(item.children, item.spread ? "\n\n" : "\n");
          return mark + box + indent(text, " ".repeat(mark.length));
        })
        .join(node.spread ? "\n\n" : "\n");
    case "table":
      // Tabs: pastes into a spreadsheet as cells.
      return node.children
        .map((row) => row.children.map((cell) => inline(cell.children)).join("\t"))
        .join("\n");
    case "break":
      return "\n";
    case "thematicBreak":
    case "definition":
      return "";
    default:
      return "value" in node ? node.value : "";
  }
}

export function toPlainText(markdown: string): string {
  return nodeText(
    fromMarkdown(normalizeMathDelimiters(markdown), {
      extensions: [gfm(), math({ singleDollarTextMath: true })],
      mdastExtensions: [gfmFromMarkdown(), mathFromMarkdown()],
    }),
  );
}
