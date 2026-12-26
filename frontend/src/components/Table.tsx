import {
  Children,
  createContext,
  Fragment,
  useContext,
  useEffect,
  useRef,
  type HTMLAttributes,
  type ReactNode,
  type TdHTMLAttributes,
} from "react";

/** Parts of replies' tables: long names wrap between their parts, wide tables scroll legibly. */

const InCell = createContext(false);

/** Shorter names stay on one line. */
const LONG = 20;
const HAS_LONG = new RegExp(`\\S{${LONG}}`);
/** The first column stays in place while scrolling unless it takes more of the width than this. */
const PIN_MAX = 0.4;

/** `a/long_file.name` → `a/`, `long_`, `file.`, `name`: a line may end after each part. */
function nameParts(word: string): string[] {
  return word.length < LONG ? [word] : word.split(/(?<=[/\\_.?&=-])(?=[\p{L}\p{N}])/u);
}

function breakable(text: string): ReactNode {
  if (!HAS_LONG.test(text)) return text; // most cells, which are drawn again as a reply streams
  const parts = text.split(/(\s+)/).flatMap((word) => {
    const [first, ...rest] = nameParts(word);
    return [first, ...rest.map((part) => [<wbr key="wbr" />, part])];
  });
  if (parts.every((part) => typeof part === "string")) return text;
  return parts.map((part, i) => <Fragment key={i}>{part}</Fragment>);
}

/** Text that, inside a table cell, may wrap within long file names and addresses. */
export function CellText({ children }: { children?: ReactNode }) {
  const inCell = useContext(InCell);
  if (!inCell) return children;
  return Children.map(children, (c) => (typeof c === "string" ? breakable(c) : c));
}

type Node = { node?: unknown };

/** Bold as streamdown draws it. */
export function Strong({ children }: { children?: ReactNode }) {
  return (
    <span className="font-semibold" data-streamdown="strong">
      <CellText>{children}</CellText>
    </span>
  );
}

export function Emphasis({ children }: { children?: ReactNode }) {
  return (
    <em>
      <CellText>{children}</CellText>
    </em>
  );
}

export function Deleted({ children }: { children?: ReactNode }) {
  return (
    <del>
      <CellText>{children}</CellText>
    </del>
  );
}

export function TableCell({
  node,
  className,
  children,
  ...rest
}: TdHTMLAttributes<HTMLTableCellElement> & Node) {
  void node; // streamdown's, not for the DOM
  return (
    <td {...rest} className={`px-4 py-2 text-sm ${className ?? ""}`} data-streamdown="table-cell">
      <InCell value={true}>
        <CellText>{children}</CellText>
      </InCell>
    </td>
  );
}

/**
 * Also watches the box its table scrolls in, which streamdown renders. The styles are in
 * index.css: `data-pinned` keeps the first column in place, `data-scrolled` draws its edge,
 * `data-more` fades the table out at `--table-edge`.
 */
export function TableHead({
  node,
  className,
  children,
  ...rest
}: HTMLAttributes<HTMLTableSectionElement> & Node) {
  void node;
  const ref = useRef<HTMLTableSectionElement>(null);
  useEffect(() => {
    const table = ref.current?.closest("table");
    const box = table?.parentElement;
    if (!table || !box) return;
    const update = () => {
      const { clientWidth, scrollWidth, scrollLeft } = box;
      const more = scrollLeft + clientWidth < scrollWidth - 1;
      const first = table.rows[0]?.cells[0]?.offsetWidth ?? 0;
      const overflows = scrollWidth > clientWidth + 1;
      table.toggleAttribute("data-pinned", overflows && first <= clientWidth * PIN_MAX);
      table.toggleAttribute("data-scrolled", scrollLeft > 0);
      table.toggleAttribute("data-more", more);
      if (more) table.style.setProperty("--table-edge", `${scrollLeft + clientWidth}px`);
    };
    const observer = new ResizeObserver(update);
    observer.observe(box);
    observer.observe(table);
    box.addEventListener("scroll", update, { passive: true });
    return () => {
      observer.disconnect();
      box.removeEventListener("scroll", update);
    };
  }, []);
  return (
    <thead {...rest} ref={ref} className={className} data-streamdown="table-header">
      {children}
    </thead>
  );
}
