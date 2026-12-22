"""Reading PDF, Word, Excel and PowerPoint files: documents.py and the file tools that use it."""

from __future__ import annotations

import datetime as dt
import io
import struct
import zipfile
import zlib
from pathlib import Path

import pytest
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from test_file_tools import ctx_for
from test_tools import make_pdf
from yudus_chat import documents
from yudus_chat.documents import DocumentError, extract
from yudus_chat.tools import files as ft


def saved(doc) -> bytes:
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def rezip(raw: bytes, change: dict[str, bytes]) -> bytes:
    """The same package with some parts replaced or added."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as a, zipfile.ZipFile(out, "w") as b:
        for name in a.namelist():
            if name not in change:
                b.writestr(name, a.read(name))
        for name, data in change.items():
            b.writestr(name, data)
    return out.getvalue()


def part(raw: bytes, name: str) -> str:
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return z.read(name).decode()


def lease() -> bytes:
    d = Document()
    d.add_heading("Lease", 0)
    d.add_heading("Terms", 2)
    d.add_paragraph("The rent is 1,250 euros.")
    d.add_paragraph("Water", style="List Bullet")
    d.add_paragraph("Heating", style="List Bullet")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "Deposit"
    t.cell(0, 1).text = "2,500\nrefundable"
    run = d.add_paragraph("Ends on ").add_run("30 June")
    d.add_comment(run, text="Check this", author="Ana")
    return saved(d)


def test_word() -> None:
    assert extract("lease.docx", lease()) == (
        "# Lease\n\n## Terms\n\nThe rent is 1,250 euros.\n\n- Water\n- Heating\n\n"
        "| Deposit | 2,500 / refundable |\n\nEnds on 30 June\n\n"
        '--- Comments ---\n[Ana on "30 June"] Check this'
    )


def test_word_reads_what_a_reader_sees() -> None:
    raw = lease()
    xml = part(raw, "word/document.xml").replace(
        "<w:t>The rent is 1,250 euros.</w:t>",
        "<w:t>Rent: </w:t></w:r>"
        '<w:del w:id="8" w:author="A"><w:r><w:delText>900</w:delText><w:t>900</w:t></w:r></w:del>'
        '<w:ins w:id="9" w:author="A"><w:r><w:t>950</w:t></w:r></w:ins>'
        "<w:r><w:instrText>PAGE</w:instrText><w:tab/><w:t>euros</w:t>",
    )
    text = extract("a.docx", rezip(raw, {"word/document.xml": xml.encode()}))
    assert "Rent: 950\teuros" in text and "900" not in text and "PAGE" not in text


def test_powerpoint() -> None:
    p = Presentation()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = "Results"
    body = s.placeholders[1].text_frame
    body.text = "Sales up"
    more = body.add_paragraph()
    more.text, more.level = "Mostly in May", 1
    s.notes_slide.notes_text_frame.text = "Thank the team"
    s = p.slides.add_slide(p.slide_layouts[6])
    data = CategoryChartData()
    data.categories = ["Jan", "Feb"]
    data.add_series("Income", (10.5, None))
    data.add_series("Costs", (5, 7))
    box = [Inches(n) for n in (1, 1, 3, 3)]
    s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, *box, data)
    s.shapes.add_table(1, 2, *box).table.cell(0, 1).text = "b"
    s._element.set("show", "0")
    assert extract("deck.pptx", saved(p)) == (
        "## Slide 1 of 2\n\n# Results\n\nSales up\n  - Mostly in May\n\n"
        "Speaker notes: Thank the team\n\n## Slide 2 of 2 (hidden)\n\n"
        "[chart]\n|  | Income | Costs |\n| Jan | 10.5 | 5 |\n| Feb |  | 7 |\n\n|  | b |"
    )


def sales() -> bytes:
    w = Workbook()
    a = w.active
    a.title = "Sales"
    a.append(["Month", "Income", "Share"])
    a.append([dt.date(2026, 1, 31), 1200.5, 0.25])
    a.append([dt.datetime(2026, 2, 28, 9, 30), 0.1 + 0.2, True])
    a["C2"].number_format = "0%"
    a["B5"] = "=SUM(B2:B3)"
    w.create_sheet("Old").sheet_state = "hidden"
    return saved(w)


def test_excel() -> None:
    assert extract("sales.xlsx", sales()) == (
        "## Sheet: Sales\n| row | A | B | C |\n| 1 | Month | Income | Share |\n"
        "| 2 | 2026-01-31 | 1200.5 | 25% |\n| 3 | 2026-02-28 09:30:00 | 0.3 | TRUE |\n"
        "| 5 |  | =SUM(B2:B3) |\nFormulas:\nB5 =SUM(B2:B3)\n\n## Sheet: Old (hidden)\n(empty)"
    )


def test_excel_shows_the_saved_value_of_a_formula() -> None:
    raw = sales()
    xml = part(raw, "xl/worksheets/sheet1.xml")
    assert "<f>SUM(B2:B3)</f><v></v>" in xml or "<f>SUM(B2:B3)</f><v />" in xml
    xml = xml.replace("<v></v>", "<v>1200.8</v>").replace("<v />", "<v>1200.8</v>")
    text = extract("a.xlsx", rezip(raw, {"xl/worksheets/sheet1.xml": xml.encode()}))
    assert "| 5 |  | 1200.8 |" in text and "B5 =SUM(B2:B3)" in text


def test_what_cannot_be_read_says_why() -> None:
    for name, raw, why in (
        ("a.doc", b"x", "Save it as .docx"),
        ("a.xlsx", b"\xd0\xcf\x11\xe0 and so on", "password"),
        ("a.docx", b"not a zip", "damaged"),
        ("a.docx", sales(), "damaged"),
        ("a.docx", saved(Document()), "no text"),
        ("a.pdf", b"nothing", "damaged"),
        ("a.odt", b"x", "Only PDF"),
    ):
        with pytest.raises(DocumentError, match=why):
            extract(name, raw)


def test_hostile_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = lease()
    (tmp_path / "secret.txt").write_text("TOP SECRET")
    uri = (tmp_path / "secret.txt").as_uri()
    xml = part(raw, "word/document.xml")
    body = xml[xml.index("<w:document") :].replace("1,250", "&x;")
    evil = f'<!DOCTYPE d [<!ENTITY x SYSTEM "{uri}">]>{body}'
    try:
        text = extract("a.docx", rezip(raw, {"word/document.xml": evil.encode()}))
    except DocumentError:
        text = ""
    assert "SECRET" not in text
    monkeypatch.setattr(documents, "MAX_UNPACKED_BYTES", 1000)
    with pytest.raises(DocumentError, match="too much"):
        extract("a.docx", raw)


def test_pdf_pages_as_pictures() -> None:
    pages, total, pictures = documents.pdf_pages(make_pdf("One", "Two", "Three"), "2-3")
    assert (pages, total, len(pictures)) == ([2, 3], 3, 2)
    png = pictures[0]
    width, height, depth, color = struct.unpack(">IIBB", png[16:26])
    assert png.startswith(b"\x89PNG") and max(width, height) == documents.PAGE_PIXELS
    size = png.index(b"IDAT") - 4
    [length] = struct.unpack(">I", png[size : size + 4])
    pixels = zlib.decompress(png[size + 8 : size + 8 + length])
    assert depth == 8 and len(pixels) == height * (1 + width * {0: 1, 2: 3, 6: 4}[color])
    assert len(set(pixels)) > 2  # something is drawn on it


def test_page_numbers() -> None:
    assert documents.page_numbers("3", 9) == [3]
    assert documents.page_numbers("[1, 5]", 9) == [1, 5]
    assert documents.page_numbers("1-4", 2) == [1, 2]  # asked before knowing how many
    assert documents.page_numbers("2\u20133,3", 9) == [2, 3]
    for spec, why in (("x", "like"), ("10", "no page"), ("0", "no page"), ("2-9", "At most 4")):
        with pytest.raises(DocumentError, match=why):
            documents.page_numbers(spec, 9)


# --- the tools -------------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    d = tmp_path / "work"
    d.mkdir()
    (d / "lease.docx").write_bytes(lease())
    (d / "sales.xlsx").write_bytes(sales())
    (d / "two.pdf").write_bytes(make_pdf("Hello", "World"))
    (d / "scan.pdf").write_bytes(make_pdf("", ""))
    (d / "notes.txt").write_text("the rent is late\n")
    return d


async def test_read_file_opens_documents(folder: Path) -> None:
    ctx = ctx_for(folder)
    r = await ft.read_file({"path": "lease.docx", "offset": 3, "limit": 3}, ctx)
    assert "     3\t## Terms\n     4\t\n     5\tThe rent is 1,250 euros.\n" in r.text
    assert "Read on with offset=6" in r.text
    assert r.summary.startswith("Lines 3-5 of ") and r.meta["document"] == "docx"
    r = await ft.read_file({"path": "two.pdf"}, ctx)
    assert "World" in r.text and not r.model_images


async def test_read_file_shows_pdf_pages(folder: Path) -> None:
    ctx = ctx_for(folder)
    r = await ft.read_file({"path": "two.pdf", "pages": "2"}, ctx)
    assert r.summary == "Page 2" and len(r.model_images) == 1
    assert r.model_images[0].startswith("data:image/png;base64,")
    r = await ft.read_file({"path": "scan.pdf"}, ctx)  # no text: pictures without being asked
    assert r.summary == "Pages 1, 2" and len(r.model_images) == 2 and "a scan" in r.text
    with pytest.raises(ft.FileToolError, match="only for PDFs"):
        await ft.read_file({"path": "lease.docx", "pages": "1"}, ctx)
    with pytest.raises(ft.FileToolError, match="the PDF has 2 pages"):
        await ft.read_file({"path": "two.pdf", "pages": "7"}, ctx)


async def test_a_long_paragraph_is_not_cut(folder: Path) -> None:
    d = Document()
    d.add_paragraph("word " * 2000 + "END")
    (folder / "long.docx").write_bytes(saved(d))
    r = await ft.read_file({"path": "long.docx"}, ctx_for(folder))
    assert "END" in r.text


async def test_search_finds_text_in_documents(folder: Path) -> None:
    ctx = ctx_for(folder)
    r = await ft.search_files({"query": "rent is"}, ctx)
    assert "lease.docx:5: The rent is 1,250 euros." in r.text
    assert "notes.txt:1: the rent is late" in r.text
    assert "1 document couldn't be searched" in r.text  # the scan
    r = await ft.search_files({"query": "SUM(", "glob": "*.xlsx"}, ctx)
    assert "B5 =SUM(B2:B3)" in r.text


async def test_a_changed_document_is_read_again(folder: Path) -> None:
    ctx = ctx_for(folder)
    await ft.read_file({"path": "lease.docx"}, ctx)
    d = Document()
    d.add_paragraph("Something new")
    (folder / "lease.docx").write_bytes(saved(d))
    assert "Something new" in (await ft.read_file({"path": "lease.docx"}, ctx)).text


async def test_documents_are_not_written_as_text(folder: Path) -> None:
    ctx = ctx_for(folder)
    for run, args in (
        (ft.write_file, {"path": "new.docx", "content": "hi"}),
        (ft.edit_file, {"path": "lease.docx", "old_text": "rent", "new_text": "price"}),
    ):
        with pytest.raises(ft.FileToolError, match="isn't text"):
            await run(args, ctx)
    assert not (folder / "new.docx").exists()
