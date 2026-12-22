"""`write_document`: a Word file from Markdown (tools/document.py)."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn

from test_file_tools import ctx_for
from yudus_chat.checkpoints import Checkpoint
from yudus_chat.tools import document
from yudus_chat.tools.files import FileToolError
from yudus_chat.tools.registry import LEFT_OUT_TEXT

SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="4000" height="100"><rect width="9"/></svg>'


async def write(folder: Path, content: str, path: str = "a.docx", **more):
    args = {"path": path, "content": content, **more}
    return await document.write_document(args, ctx_for(folder))


async def test_markdown_becomes_real_word_parts(tmp_path: Path) -> None:
    r = await write(
        tmp_path,
        "# Offer *now*\n\nA **bold** [link](https://a.example/?x=1&y=2) &amp; `code`\x01\n\n"
        "| Item | Cost |\n|---|--:|\n| Desk | 5<br>6 |\n\n\\pagebreak\n\n> said\n\n"
        "```\na\n\tb\n```\n\n---\n",
        "out/a.docx",
    )
    assert r.text.startswith("Created out/a.docx (about") and "1 table" in r.text
    doc = Document(str(tmp_path / "out" / "a.docx"))
    styles = [p.style.name for p in doc.paragraphs]
    assert styles[0] == "Heading 1" and "Quote" in styles
    assert doc.core_properties.title == "Offer now"
    p = doc.paragraphs[1]
    assert p.text == "A bold link & code"
    assert [run.text for run in p.runs if run.bold] == ["bold"]
    assert p.hyperlinks[0].address == "https://a.example/?x=1&y=2"
    table = doc.tables[0]
    assert [c.text for c in table.rows[0].cells] == ["Item", "Cost"]
    assert table.rows[0]._tr.trPr.find(qn("w:tblHeader")) is not None
    assert table.cell(1, 1).text == "5\n6"
    assert any("a\n\tb" in p.text for p in doc.paragraphs)
    # Word wants a paragraph's settings in this order.
    order = ["pStyle", "numPr", "pBdr", "shd", "spacing", "ind", "jc"]
    for props in doc.element.body.iter(qn("w:pPr")):
        at = [order.index(e.tag.rpartition("}")[2]) for e in props]
        assert at == sorted(at)


async def test_each_list_counts_by_itself(tmp_path: Path) -> None:
    await write(tmp_path, "1. a\n   - in\n2. b\n\ntext\n\n1. c\n\nmore\n\n5. d\n\n- [x] e\n")
    doc = Document(str(tmp_path / "a.docx"))
    items = {p.text: p for p in doc.paragraphs}
    numbers = {t: items[t]._p.pPr.numPr.numId.val for t in "abcd"}
    assert numbers["a"] == numbers["b"] and len(set(numbers.values())) == 3
    assert items["in"].style.name == "List Bullet 2" and "☑ e" in items
    numbering = doc.part.numbering_part.element
    num = next(n for n in numbering.num_lst if n.numId == numbers["d"])
    assert num.find(f".//{qn('w:startOverride')}").get(qn("w:val")) == "5"


async def test_pictures_from_the_folder(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "pics").mkdir()
    (tmp_path / "pics" / "a b.svg").write_text(SVG)
    for src in ("pics/a%20b.svg", "../pics/a%20b.svg"):
        r = await write(tmp_path, f"![Sales]({src})", "docs/a.docx")
        assert "1 picture" in r.text
        doc = Document(str(tmp_path / "docs" / "a.docx"))
        shape, section = doc.inline_shapes[0], doc.sections[0]
        assert shape.width <= section.page_width - section.left_margin - section.right_margin
        assert shape._inline.docPr.get("descr") == "Sales"
    (tmp_path / "bad.png").write_text("no")
    for src, why in (
        ("https://a.example/a.png", "isn't a file in the folder"),
        ("none.png", "isn't in the folder"),
        ("../../secret.png", "isn't in the folder"),
        ("bad.png", "can't be read"),
    ):
        with pytest.raises(FileToolError, match=why):
            await write(tmp_path, f"![x]({src})", "b.docx")
    assert not (tmp_path / "b.docx").exists()


async def test_page_settings(tmp_path: Path) -> None:
    await write(tmp_path, "a", paper="Letter", landscape=True, page_numbers=False)
    section = Document(str(tmp_path / "a.docx")).sections[0]
    assert section.orientation == WD_ORIENT.LANDSCAPE and section.page_width > section.page_height
    assert not section.footer.paragraphs or not section.footer.paragraphs[0]._p.xpath(".//w:t")
    await write(tmp_path, "a", "b.docx")
    section = Document(str(tmp_path / "b.docx")).sections[0]
    assert round(section.page_width.mm) == 210
    assert section.footer._element.xpath(".//w:fldSimple")


async def test_replacing_shows_a_diff_and_can_be_undone(tmp_path: Path) -> None:
    await write(tmp_path, "one\n\ntwo")
    before = (tmp_path / "a.docx").read_bytes()
    ctx = ctx_for(tmp_path)
    ctx.checkpoint = keep = Checkpoint(tmp_path / "kept", "r1", tmp_path)
    args = {"path": "a.docx", "content": "one\n\nthree"}
    shown = await document.preview_document(args, ctx)
    assert shown["replaces_document"] and "-two" in shown["diff"] and "+three" in shown["diff"]
    assert (tmp_path / "a.docx").read_bytes() == before
    r = await document.write_document(args, ctx)
    assert r.text.startswith("Replaced")
    assert any(f.read_bytes() == before for f in keep.dir.rglob("*") if f.is_file())


async def test_what_is_refused(tmp_path: Path) -> None:
    for args, why in (
        ({"path": "a.doc", "content": "x"}, "must end in .docx"),
        ({"path": "a.docx", "content": " "}, "whole text"),
        ({"path": "a.docx", "content": LEFT_OUT_TEXT}, "Nothing was changed"),
        ({"path": "a.docx", "content": "x", "paper": "A3"}, "A4 or Letter"),
        ({"path": "../a.docx", "content": "x"}, "outside"),
    ):
        with pytest.raises(FileToolError, match=why):
            await document.write_document(args, ctx_for(tmp_path))


async def test_lines_and_columns(tmp_path: Path) -> None:
    long = "a line that was wrapped at some width, as people do in text files\n"
    await write(
        tmp_path,
        f"Ms Tran\nLotus Trading\n\n{long}{long}end\n\n| Quantity | x |\n|-|-|\n| 4 | "
        + "word " * 50
        + "|",
    )
    doc = Document(str(tmp_path / "a.docx"))
    assert doc.paragraphs[0].text == "Ms Tran\nLotus Trading"
    assert "\n" not in doc.paragraphs[1].text
    narrow, wide = (c.width for c in doc.tables[0].rows[0].cells)
    assert narrow.mm > 20 and wide > 3 * narrow
