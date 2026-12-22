"""`edit_file` on Word files: the text changes, the formatting stays (tools/document_edit.py)."""

from __future__ import annotations

import copy
import io
import random
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from test_file_tools import ctx_for
from yudus_chat import documents
from yudus_chat.checkpoints import Checkpoint
from yudus_chat.tools import document_edit, files
from yudus_chat.tools.files import FileToolError


def make(path: Path) -> None:
    d = Document()
    d.add_heading("Offer", 1)
    p = d.add_paragraph("Dear ")
    p.add_run("Ms Tran").bold = True
    p.add_run(", the discount is ")
    run = p.add_run("8%")
    run.font.color.rgb = RGBColor(255, 0, 0)
    p.add_run(" on all chairs.")
    d.add_heading("Terms", 2)
    for text in ("Delivery in three weeks", "Valid for 30 days"):
        d.add_paragraph(text, style="List Bullet")
    t = d.add_table(rows=0, cols=3)
    t.style = "Table Grid"
    for row in (("Item", "Discount", "Price"), ("Chair", "8%", "118.68"), ("Desk", "8%", "92.00")):
        for cell, text in zip(t.add_row().cells, row, strict=True):
            cell.paragraphs[0].add_run(text).font.size = Pt(9)
    for cell in t.rows[0].cells:
        cell.paragraphs[0].runs[0].bold = True
    d.add_paragraph("Yours sincerely,").paragraph_format.space_before = Pt(30)
    d.save(str(path))


async def edit(folder: Path, old: str, new: str, path: str = "a.docx", **more):
    args = {"path": path, "old_text": old, "new_text": new, **more}
    return await files.edit_file(args, ctx_for(folder))


def text_of(path: Path) -> str:
    return documents.extract(path.name, path.read_bytes())


async def test_words_change_and_keep_their_look(tmp_path: Path) -> None:
    path = tmp_path / "a.docx"
    make(path)
    before = zipfile.ZipFile(io.BytesIO(path.read_bytes()))
    r = await edit(
        tmp_path, "Dear Ms Tran, the discount is 8% on", "Dear Mr Le, the discount is 10% on"
    )
    assert r.text.startswith("Edited a.docx: replaced the text at line 3")
    assert "-Dear Ms Tran" in r.meta["diff"] and "+Dear Mr Le" in r.meta["diff"]
    p = Document(str(path)).paragraphs[1]
    assert p.text == "Dear Mr Le, the discount is 10% on all chairs."
    assert [(run.text, run.bold) for run in p.runs][:3] == [
        ("Dear ", None),
        ("Mr Le", True),
        (", the discount is ", None),
    ]
    assert p.runs[3].text == "10%" and p.runs[3].font.color.rgb == RGBColor(255, 0, 0)
    after = zipfile.ZipFile(path)
    for n in before.namelist():
        assert n == "word/document.xml" or before.read(n) == after.read(n)


async def test_all_matches_in_text_and_table(tmp_path: Path) -> None:
    path = tmp_path / "a.docx"
    make(path)
    with pytest.raises(FileToolError, match="3 times"):
        await edit(tmp_path, "8%", "10%")
    await edit(tmp_path, "8%", "10%", replace_all=True)
    d = Document(str(path))
    assert "8%" not in text_of(path) and text_of(path).count("10%") == 3
    assert d.tables[0].cell(1, 1).paragraphs[0].runs[0].font.size == Pt(9)


async def test_paragraphs_items_and_headings_come_and_go(tmp_path: Path) -> None:
    path = tmp_path / "a.docx"
    make(path)
    await edit(
        tmp_path,
        "## Terms\n\n- Delivery in three weeks\n- Valid for 30 days",
        "## Terms\n\n- Delivery in two weeks\n- Payment in **14 days**\n- Valid for 30 days\n\n"
        "## Contact\n\nCall Ana.",
    )
    d = Document(str(path))
    look = [(p.text, p.style.name) for p in d.paragraphs[2:8]]
    assert look == [
        ("Terms", "Heading 2"),
        ("Delivery in two weeks", "List Bullet"),
        ("Payment in 14 days", "List Bullet"),
        ("Valid for 30 days", "List Bullet"),
        ("Contact", "Heading 2"),
        ("Call Ana.", "Normal"),
    ]
    assert [(r.text, r.bold) for r in d.paragraphs[4].runs][-1] == ("14 days", True)
    assert not d.paragraphs[7].runs[0].bold
    await edit(tmp_path, "## Contact\n\nCall Ana.\n\n", "")
    await edit(tmp_path, "- Payment in 14 days\n", "")
    assert "Contact" not in text_of(path) and "Payment" not in text_of(path)
    await edit(tmp_path, "## Terms", "# Terms")
    assert Document(str(path)).paragraphs[2].style.name == "Heading 1"


async def test_table_rows(tmp_path: Path) -> None:
    path = tmp_path / "a.docx"
    make(path)
    row = "| Chair | 8% | 118.68 |"
    await edit(tmp_path, row, row + "\n| Lamp | 5% | 20.00 |\n|Sofa|0%||")
    t = Document(str(path)).tables[0]
    assert [[c.text for c in r.cells] for r in t.rows] == [
        ["Item", "Discount", "Price"],
        ["Chair", "8%", "118.68"],
        ["Lamp", "5%", "20.00"],
        ["Sofa", "0%", ""],
        ["Desk", "8%", "92.00"],
    ]
    run = t.cell(2, 0).paragraphs[0].runs[0]
    assert run.font.size == Pt(9) and not run.bold
    await edit(tmp_path, "| Sofa | 0% |  |\n", "")
    await edit(tmp_path, "| Lamp | 5% |", "| Tall lamp | 5% |")
    t = Document(str(path)).tables[0]
    assert len(t.rows) == 4 and t.cell(2, 0).text == "Tall lamp"
    with pytest.raises(FileToolError, match="as many cells"):
        await edit(tmp_path, "Yours sincerely,", "| a | b |\n\nYours sincerely,")
    with pytest.raises(FileToolError, match="between two rows"):
        await edit(tmp_path, "118.68 |\n", "118.68 |\nHello\n")


async def test_empty_paragraphs_as_space(tmp_path: Path) -> None:
    d = Document()
    for text in ("One", "", "Two", "", "Three"):
        d.add_paragraph(text)
    d.save(str(tmp_path / "a.docx"))
    await edit(tmp_path, "One\n\nTwo", "One\n\nNew\n\nTwo")
    texts = lambda: [p.text for p in Document(str(tmp_path / "a.docx")).paragraphs]  # noqa: E731
    assert texts() == ["One", "", "New", "", "Two", "", "Three"]
    await edit(tmp_path, "New\n\n", "")
    assert texts() == ["One", "", "Two", "", "Three"]


async def test_line_breaks_and_links(tmp_path: Path) -> None:
    d = Document()
    p = d.add_paragraph("Ms Tran\nLotus Trading\nHue")
    p = d.add_paragraph("See ")
    link = OxmlElement("w:hyperlink")
    link.append(copy.deepcopy(p.add_run("our site").element))
    p.runs[-1]._r.getparent().replace(p.runs[-1]._r, link)
    d.save(str(tmp_path / "a.docx"))
    await edit(tmp_path, "Lotus Trading\nHue", "Lotus Ltd\n12 Le Loi\nHue")
    await edit(tmp_path, "See our site", "See our site today")
    d = Document(str(tmp_path / "a.docx"))
    assert d.paragraphs[0].text == "Ms Tran\nLotus Ltd\n12 Le Loi\nHue"
    assert len(d.paragraphs[0]._p.findall(f".//{qn('w:br')}")) == 3
    assert d.paragraphs[1].text == "See our site today"


async def test_what_is_refused_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "a.docx"
    make(path)
    before = path.read_bytes()
    for old, new, why in (
        ("not there", "x", "wasn't found"),
        ("Yours sincerely,", "Yours sincerely,[^1]", "New footnotes"),
        ("| Chair | 8% | 118.68 |", "| Chair | 118.68 |", "as many cells"),
    ):
        with pytest.raises(FileToolError, match=why):
            await edit(tmp_path, old, new)
    (tmp_path / "b.docx").write_text("no")
    with pytest.raises(FileToolError):
        await edit(tmp_path, "no", "yes", "b.docx")
    with pytest.raises(FileToolError, match="use write_document; to change one, edit_file"):
        await files.write_file({"path": "a.docx", "content": "x"}, ctx_for(tmp_path))
    assert path.read_bytes() == before


async def test_preview_and_undo(tmp_path: Path) -> None:
    path = tmp_path / "a.docx"
    make(path)
    before = path.read_bytes()
    ctx = ctx_for(tmp_path)
    ctx.checkpoint = keep = Checkpoint(tmp_path / "kept", "r1", tmp_path)
    args = {"path": "a.docx", "old_text": "three weeks", "new_text": "a month"}
    shown = await files.preview_edit(args, ctx)
    assert "+- Delivery in a month" in shown["diff"] and path.read_bytes() == before
    await files.edit_file(args, ctx)
    assert "a month" in text_of(path)
    assert any(f.read_bytes() == before for f in keep.dir.rglob("*") if f.is_file())


def test_many_random_edits(tmp_path: Path) -> None:
    """Whatever is changed, the file reads as it should, or the edit is refused."""
    pick = random.Random(3)
    path = tmp_path / "a.docx"
    make(path)
    raw = path.read_bytes()
    done = 0
    for _ in range(150):
        text = documents.extract("a.docx", raw)
        blocks = text.split("\n\n")
        i = pick.randrange(len(blocks))
        words = blocks[i].split(" ")
        k = pick.randrange(len(words))
        what = pick.choice(["word", "drop word", "add word", "block", "drop block"])
        new = list(blocks)
        if what == "block" or (what == "drop block" and len(blocks) < 5):
            new.insert(i, pick.choice(["New text here.", "## More", "- one\n- two"]))
        elif what == "drop block":
            del new[i]
        elif blocks[i].startswith(("|", "#", "-")) and words[k].strip("|#-\n ") != words[k]:
            continue
        else:
            words[k : k + (what != "add word")] = [] if what == "drop word" else ["zebra"]
            new[i] = " ".join(words)
        wanted = "\n\n".join(new)
        a = document_edit._same(text, wanted)
        b = document_edit._same(text[a:][::-1], wanted[a:][::-1])
        change = (a, len(text) - b, wanted[a : len(wanted) - b])
        try:
            raw, _ = document_edit.apply("a.docx", raw, text, [change])
        except document_edit.EditError:
            continue
        done += 1
        assert " ".join(documents.extract("a.docx", raw).split()) == " ".join(wanted.split())
        Document(io.BytesIO(raw))
    assert done > 100
