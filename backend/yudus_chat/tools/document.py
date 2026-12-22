"""`write_document`: a Word file from Markdown.

Models write Markdown well, so that is what they give: headings, lists, tables, quotes, code,
links and pictures from the folder become real Word ones (styles, numbering, header rows), so the
user can restyle the file or add a table of contents in Word.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import re
from pathlib import Path
from typing import Any

from .. import documents
from . import files
from .files import FileToolError, Folder, Planned
from .registry import Tool, ToolContext, ToolResult
from .workbook import text_of

MAX_CHARS = 1_000_000
MAX_PICTURE_BYTES = 20_000_000
PICTURES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff"}
WRAPPED = 60  # characters
FONT, CODE_FONT = "Calibri", "Consolas"
_BREAK = re.compile(r" *<br\s*/?> *", re.I)
_NEW_PAGE = re.compile(r"\\(?:pagebreak|newpage)|<!--\s*page ?break\s*-->", re.I)
_TASK = re.compile(r"\[([ xX])\]\s+")
# Characters XML can't have.
_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_LINK = re.compile(r"(?:https?://|mailto:)", re.I)


def _set_font(style: Any, name: str) -> None:
    """The template's styles name the theme's fonts, which win over a plain font name."""
    from docx.oxml.ns import qn

    fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
    fonts.attrib.clear()
    for which in ("ascii", "hAnsi", "cs", "eastAsia"):
        fonts.set(qn(f"w:{which}"), name)


def _element(tag: str, **attrs: str) -> Any:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    e = OxmlElement(f"w:{tag}")
    for k, v in attrs.items():
        e.set(qn(f"w:{k}"), v)
    return e


def _shade(color: str) -> Any:
    return _element("shd", val="clear", color="auto", fill=color)


def _add_to_paragraph(p: Any, e: Any) -> None:
    """Paragraph settings have a fixed order, and Word can call a file damaged without it."""
    p._p.get_or_add_pPr().insert_element_before(
        e, "w:tabs", "w:spacing", "w:ind", "w:contextualSpacing", "w:jc", "w:rPr"
    )


class _Writer:
    def __init__(self, folder: Folder, beside: Path, paper: str, landscape: bool) -> None:
        from docx import Document
        from docx.enum.section import WD_ORIENT
        from docx.shared import Mm, Pt

        self.folder, self.beside = folder, beside
        self.doc = Document()
        section = self.doc.sections[0]
        size = (Mm(216), Mm(279)) if paper == "letter" else (Mm(210), Mm(297))
        if landscape:
            section.orientation = WD_ORIENT.LANDSCAPE
            size = size[::-1]
        section.page_width, section.page_height = size
        section.left_margin = section.right_margin = Mm(25)
        section.top_margin = section.bottom_margin = Mm(22)
        self.width = section.page_width - section.left_margin - section.right_margin
        self.height = section.page_height - section.top_margin - section.bottom_margin
        styles = self.doc.styles
        for name in ("Normal", *(f"Heading {n}" for n in range(1, 7))):
            _set_font(styles[name], FONT)
        for n, size in enumerate((20, 15, 12.5), 1):
            styles[f"Heading {n}"].font.size = Pt(size)
            styles[f"Heading {n}"].paragraph_format.space_after = Pt(4)
        normal = styles["Normal"]
        normal.font.size = Pt(11)
        normal.paragraph_format.space_after = Pt(8)
        normal.paragraph_format.line_spacing = 1.1
        self.wrapped = False
        self.pictures = 0
        self.tables = 0

    def paragraph(self, style: str | None, box: Any = None) -> Any:
        return (box or self.doc).add_paragraph(style=style)

    # Blocks

    def blocks(self, nodes: list[Any], quote: bool = False) -> None:
        for node in nodes:
            kind = node.type
            if kind == "heading":
                self.inline(self.paragraph(f"Heading {node.tag[1:]}"), node.children)
            elif kind == "paragraph":
                raw = node.children[0].content.strip() if node.children else ""
                if _NEW_PAGE.fullmatch(raw):
                    self.doc.add_page_break()
                else:
                    self.inline(self.paragraph("Quote" if quote else None), node.children)
            elif kind in ("bullet_list", "ordered_list"):
                self.list(node, 1)
            elif kind == "table":
                self.table(node)
            elif kind in ("fence", "code_block"):
                self.code(node.content)
            elif kind == "blockquote":
                self.blocks(node.children, quote=True)
            elif kind == "hr":
                self.rule()

    def list(self, node: Any, depth: int) -> None:
        ordered = node.type == "ordered_list"
        level = min(depth, 3)
        suffix = "" if level == 1 else f" {level}"
        style = ("List Number" if ordered else "List Bullet") + suffix
        number = self.numbering(style, int(node.attrs.get("start", 1))) if ordered else None
        for item in node.children:
            first = True
            for child in item.children:
                if child.type in ("bullet_list", "ordered_list"):
                    if first:  # an item that starts with a list has no text of its own
                        self.item(style, number)
                    self.list(child, depth + 1)
                elif child.type == "paragraph":
                    if first:
                        self.inline(self.item(style, number), child.children, task=True)
                    else:
                        self.inline(self.paragraph("List Continue" + suffix), child.children)
                else:
                    if first:
                        self.item(style, number)
                    self.blocks([child])
                first = False
            if first:
                self.item(style, number)

    def item(self, style: str, number: int | None) -> Any:
        p = self.paragraph(style)
        if number is not None:
            props = p._p.get_or_add_pPr().get_or_add_numPr()
            props.get_or_add_ilvl().val = 0
            props.get_or_add_numId().val = number
        return p

    def numbering(self, style: str, start: int) -> int:
        """A numbering of its own for each list, or Word would count on from the last one."""
        from docx.oxml.ns import qn

        numbering = self.doc.part.numbering_part.element
        own = self.doc.styles[style].element.pPr.numPr.numId.val
        like = next(n for n in numbering.num_lst if n.numId == own)
        num = numbering.add_num(like.find(qn("w:abstractNumId")).get(qn("w:val")))
        num.add_lvlOverride(ilvl=0).add_startOverride(max(0, start))
        return num.numId

    def table(self, node: Any) -> None:
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Mm, Pt

        rows = [(part.type == "thead", row) for part in node.children for row in part.children]
        columns = max(len(row.children) for _, row in rows)
        table = self.doc.add_table(rows=0, cols=columns)
        table.style = "Table Grid"
        self.tables += 1
        sides = {"center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT}
        longest, words = [1] * columns, [1] * columns
        for head, row in rows:
            made = table.add_row()
            props = made._tr.get_or_add_trPr()
            props.append(_element("cantSplit"))
            if head:
                props.append(_element("tblHeader"))  # again on each page
            for i, (cell, given) in enumerate(zip(made.cells, row.children, strict=False)):
                p = cell.paragraphs[0]
                p.paragraph_format.space_after = p.paragraph_format.space_before = Pt(2)
                side = re.search(r"text-align:(\w+)", str(given.attrs.get("style") or ""))
                if side and side[1] in sides:
                    p.alignment = sides[side[1]]
                self.inline(p, given.children, bold=head)
                if head:
                    cell._tc.get_or_add_tcPr().append(_shade("E7ECF2"))
                text = max(_BREAK.split(p.text), key=len, default="")
                longest[i] = max(longest[i], min(len(text), 60))
                words[i] = max(words[i], max(map(len, p.text.split()), default=1))
        # Room for each column's longest word, and the rest by how much text it has. If even the
        # words don't fit, all get less.
        least = [Mm(5 + 2.3 * min(n, 30)) for n in words]
        rest = max(0, self.width - sum(least))
        squeeze = min(1, self.width / sum(least))
        table.autofit = False
        for i in range(columns):
            width = int(least[i] * squeeze + rest * longest[i] / sum(longest))
            table.columns[i].width = width
            for cell in table.columns[i].cells:
                cell.width = width
        self.paragraph(None).paragraph_format.space_after = Pt(4)

    def code(self, text: str) -> None:
        from docx.shared import Pt

        p = self.paragraph(None)
        p.paragraph_format.line_spacing = 1.0
        _add_to_paragraph(p, _shade("F3F4F6"))
        run = p.add_run(_BAD.sub("", text.rstrip("\n")))  # \n and \t become Word's own
        run.font.size = Pt(9.5)
        self.code_font(run)

    def code_font(self, run: Any) -> None:
        from docx.oxml.ns import qn

        run.font.name = CODE_FONT
        fonts = run._r.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:cs"), CODE_FONT)

    def rule(self) -> None:
        p = self.paragraph(None)
        borders = _element("pBdr")
        borders.append(_element("bottom", val="single", sz="6", space="1", color="A0A0A0"))
        _add_to_paragraph(p, borders)

    # Text

    def inline(self, p: Any, nodes: list[Any], bold: bool = False, task: bool = False) -> None:
        look = {"bold": True} if bold else {}
        for node in nodes:
            children = node.children if node.type == "inline" else [node]
            # A line break in Markdown is only a space, but models write addresses that way. It
            # is one here too, unless the text looks wrapped at some width.
            lines = node.content.split("\n")[:-1]
            self.wrapped = bool(lines) and min(map(len, lines)) >= WRAPPED
            text = children[0].content if children and children[0].type == "text" else ""
            if task and (m := _TASK.match(text)):
                p.add_run("☐ " if m[1] == " " else "☑ ")
                self.spans(p, children, look, skip=m.end())
                continue
            self.spans(p, children, look)

    def spans(
        self, p: Any, nodes: list[Any], look: dict[str, bool], link: Any = None, skip: int = 0
    ) -> None:
        for node in nodes:
            kind = node.type
            if kind == "text":
                for i, part in enumerate(_BREAK.split(node.content[skip:])):
                    if i:
                        p.add_run().add_break()
                    self.run(p, part, look, link)
            elif kind == "softbreak" and self.wrapped:
                self.run(p, " ", look, link)
            elif kind in ("softbreak", "hardbreak"):
                p.add_run().add_break()
            elif kind == "code_inline":
                self.run(p, node.content, look, link, code=True)
            elif kind in ("strong", "em", "s"):
                name = {"strong": "bold", "em": "italic", "s": "strike"}[kind]
                self.spans(p, node.children, {**look, name: True}, link)
            elif kind == "link":
                self.link(p, node, look)
            elif kind == "image":
                self.picture(p, node, look)
            elif node.children:
                self.spans(p, node.children, look, link)
            elif node.content:
                self.run(p, node.content, look, link)
            skip = 0

    def run(
        self, p: Any, text: str, look: dict[str, bool], link: Any = None, code: bool = False
    ) -> None:
        from docx.shared import RGBColor

        text = _BAD.sub("", text)
        if not text:
            return
        run = p.add_run(text)
        for name in look:
            setattr(run.font, name, True)
        if code:
            self.code_font(run)
        if link is not None:
            run.font.color.rgb = RGBColor(0x05, 0x63, 0xC1)
            run.font.underline = True
            link.append(run._r)

    def link(self, p: Any, node: Any, look: dict[str, bool]) -> None:
        from docx.opc.constants import RELATIONSHIP_TYPE
        from docx.oxml.ns import qn

        url = str(node.attrs.get("href") or "")
        if not _LINK.match(url):  # a place in the text or a file: Word would look elsewhere
            self.spans(p, node.children, look)
            return
        box = _element("hyperlink")
        box.set(qn("r:id"), p.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
        p._p.append(box)
        self.spans(p, node.children, look, box)

    def picture(self, p: Any, node: Any, look: dict[str, bool]) -> None:
        from urllib.parse import unquote

        src = str(node.attrs.get("src") or "")
        alt = _BAD.sub("", node.content or "")
        if re.match(r"[a-z][a-z0-9+.-]+:", src, re.I):
            raise FileToolError(
                f"The picture {src[:100]} isn't a file in the folder. Only those can be put in."
            )
        # As the other tools' paths are, or as a Markdown file's would be.
        name = unquote(src)
        path = None
        for place in (name, f"{self.folder.rel(self.beside)}/{name}"):
            with contextlib.suppress(FileToolError):  # outside the folder
                if (at := self.folder.resolve(place)).is_file():
                    path = at
                    break
        if path is None:
            raise FileToolError(f"The picture {name} isn't in the folder.")
        if path.stat().st_size > MAX_PICTURE_BYTES:
            raise FileToolError(f"The picture {name} is too big.")
        suffix, data = path.suffix.lower(), path.read_bytes()
        if suffix == ".svg":
            data = _svg_png(data, name)
        elif suffix not in PICTURES:
            raise FileToolError(f"{name} can't go in a Word file: use PNG, JPEG, GIF or SVG.")
        try:
            shape = p.add_run().add_picture(io.BytesIO(data))
        except Exception as exc:
            raise FileToolError(f"The picture {name} can't be read.") from exc
        scale = min(1.0, self.width / shape.width, self.height * 0.8 / shape.height)
        shape.width, shape.height = int(shape.width * scale), int(shape.height * scale)
        shape._inline.docPr.set("descr", alt)
        self.pictures += 1

    def page_numbers(self) -> None:
        from docx.enum.text import WD_ALIGN_PARAGRAPH

        p = self.doc.sections[0].footer.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        field = _element("fldSimple", instr="PAGE")
        p._p.append(field)
        run = p.add_run("1")
        field.append(run._r)


def _svg_png(data: bytes, name: str) -> bytes:
    import resvg_py

    try:
        return bytes(
            resvg_py.svg_to_bytes(svg_string=data.decode("utf-8"), zoom=2, background="white")
        )
    except Exception as exc:
        raise FileToolError(f"The picture {name} can't be read.") from exc


def build(
    folder: Folder,
    path: Path,
    content: str,
    paper: str = "a4",
    landscape: bool = False,
    page_numbers: bool = True,
) -> tuple[bytes, _Writer]:
    from markdown_it import MarkdownIt
    from markdown_it.tree import SyntaxTreeNode

    # Raw HTML stays off: it would be left out without a word.
    tokens = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    tree = SyntaxTreeNode(tokens.parse(content))
    writer = _Writer(folder, path.parent, paper, landscape)
    writer.blocks(tree.children)
    if page_numbers:
        writer.page_numbers()
    props = writer.doc.core_properties
    heading = next((n for n in tree.children if n.type == "heading"), None)
    title = heading.children[0].content if heading and heading.children else path.stem
    props.title = _BAD.sub("", re.sub(r"[*_`]", "", title))[:255]
    props.author = props.comments = ""
    out = io.BytesIO()
    writer.doc.save(out)
    return out.getvalue(), writer


def plan(folder: Folder, path: Path, content: str, options: dict[str, Any]) -> Planned:
    files._check_writable(folder, path)
    rel = folder.rel(path)
    data, made = build(folder, path, content, **options)
    created = not path.exists()
    after = documents.extract(path.name, data)
    meta: dict[str, Any] = {"path": rel, "created": created, "bytes": len(data)}
    if not created:
        meta["replaces_document"] = True
    meta.update(files.file_diff(None if created else text_of(path), after))
    has = [files._count(len(content.split()), "word")]
    if made.tables:
        has.append(files._count(made.tables, "table"))
    if made.pictures:
        has.append(files._count(made.pictures, "picture"))
    text = f"{'Created' if created else 'Replaced'} {rel} (about {', '.join(has)})."
    return Planned(path, data, text, meta)


def _args(args: dict[str, Any], ctx: ToolContext) -> tuple[Folder, Path, str, dict[str, Any]]:
    folder = Folder.of(ctx)
    path = folder.resolve(args.get("path"))
    if path.suffix.lower() != ".docx":
        raise FileToolError("The path must end in .docx. For a text file, use write_file.")
    content = args.get("content")
    if not isinstance(content, str) or not content.strip():
        raise FileToolError("Give the document's whole text as content, in Markdown.")
    if len(content) > MAX_CHARS:
        raise FileToolError("That is too long for one document.")
    files._check_whole(content)
    paper = str(args.get("paper") or "A4").strip().lower()
    if paper not in ("a4", "letter"):
        raise FileToolError("paper is A4 or Letter.")
    options = {
        "paper": paper,
        "landscape": args.get("landscape") is True,
        "page_numbers": args.get("page_numbers") is not False,
    }
    return folder, path, content, options


async def write_document(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder, path, content, options = _args(args, ctx)
    async with files.lock(path):
        planned = await asyncio.to_thread(plan, folder, path, content, options)
        await asyncio.to_thread(files.store, planned, ctx.checkpoint)
    summary = "Created" if planned.meta["created"] else "Replaced"
    return ToolResult(planned.text, summary=summary, meta=planned.meta)


async def preview_document(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return (await asyncio.to_thread(plan, *_args(args, ctx))).meta


TOOL = Tool(
    name="write_document",
    title="Write Word file",
    group=files.GROUP,
    needs_folder=True,
    cache=False,
    own_limits=True,
    description=(
        "Make a Word file (.docx) in the chat's folder from Markdown: headings, paragraphs, "
        "**bold**, *italic*, lists, tables, quotes, code, links, and pictures from the folder as "
        "![what it shows](charts/sales.png). A line with only \\pagebreak starts a new page. "
        "Write the text as it should be in the document, without notes about it. It writes the "
        "whole file: an existing one is replaced, and its own formatting, pictures and comments "
        "are lost, so don't use it to change a document the user made unless they agree; write a "
        "new file."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {**files._PATH, "description": "Ends in .docx, e.g. letters/offer.docx"},
            "content": {"type": "string", "description": "The whole document, in Markdown"},
            "paper": {"type": "string", "enum": ["A4", "Letter"], "description": "A4 if left out"},
            "landscape": {"type": "boolean", "description": "true for wide pages"},
            "page_numbers": {
                "type": "boolean",
                "description": "false for none, as in a one-page letter",
            },
        },
        "required": ["path", "content"],
    },
    run=write_document,
    preview=preview_document,
    aliases={
        **files._PATH_ALIASES,
        "text": "content",
        "markdown": "content",
        "body": "content",
    },
    needs_approval=True,
)
