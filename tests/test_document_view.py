"""Documents in the preview pane: document_view.py and its addresses in routes/preview.py."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches

from test_documents import lease, sales, saved
from test_preview import _chat, _info, client  # noqa: F401 (fixture)
from test_tools import make_pdf
from yudus_chat import document_view, documents
from yudus_chat.document_view import page
from yudus_chat.documents import DocumentError

TINY = documents._png(2, 2, 6, 3, bytes(12))


def test_word() -> None:
    d = Document(io.BytesIO(lease()))
    d.add_heading("Agreement", 0)  # the Title style
    d.add_paragraph("<script>alert(1)</script>")
    d.add_picture(io.BytesIO(TINY))
    html = page("a.docx", saved(d))
    assert "<h2>Terms</h2>" in html and "<li>Water</li>" in html and "<table>" in html
    assert "&lt;script&gt;" in html and "<script" not in html
    assert 'src="data:image/png;base64,' in html and "<h1>Agreement</h1>" in html


def test_excel(monkeypatch: pytest.MonkeyPatch) -> None:
    w = Workbook()
    w.active.title = "A&B"
    for i in range(5):
        w.active.append([i, "<b>", "=A1"])
    w.create_sheet("Two").sheet_state = "hidden"
    monkeypatch.setattr(document_view, "MAX_ROWS", 3)
    monkeypatch.setattr(document_view, "MAX_COLUMNS", 2)
    html = page("a.xlsx", saved(w))
    assert ">A&amp;B</label>" in html and ">Two (hidden)</label>" in html
    assert '<tr><th>3</th><td class="n">2</td><td>&lt;b&gt;</td></tr>' in html
    assert "<th>4</th>" not in html and "<th>C</th>" not in html
    assert document_view._grid_cell("13.66667%") == (
        '<td class="n" title="13.66667%">13.6667%</td>'
    )
    assert "first 3 rows" in html and "first 2 of 3 columns" in html and "is empty" in html


def test_slides() -> None:
    p = Presentation()
    s = p.slides.add_slide(p.slide_layouts[5])
    s.shapes.title.text = "Results <1>"
    s.shapes.add_picture(io.BytesIO(TINY), Inches(1), Inches(1))
    s.shapes.add_table(1, 2, *[Inches(1)] * 4).table.cell(0, 0).text = "a"
    s.notes_slide.notes_text_frame.text = "Smile"
    html = page("a.pptx", saved(p))
    assert "<h2>Results &lt;1&gt;</h2>" in html and "Speaker notes: Smile" in html
    assert "<td>a</td><td></td>" in html and 'src="data:image/png;base64,' in html
    assert "not their layout" in html


def test_damaged_files() -> None:
    for name in ("a.docx", "a.xlsx", "a.pptx", "a.pdf"):
        with pytest.raises(DocumentError, match="damaged"):
            page(name, b"nothing")
    with pytest.raises(DocumentError, match="damaged"):
        page("a.docx", sales())


def test_the_pane_gets_a_page_without_rights(client, tmp_path: Path) -> None:  # noqa: F811
    folder = tmp_path / "f"
    folder.mkdir()
    (folder / "two.pdf").write_bytes(make_pdf("Hello", "World"))
    (folder / "lease.docx").write_bytes(lease())
    (folder / "bad.xlsx").write_bytes(b"x")
    (folder / "a.html").write_text("<p>")
    chat = _chat(client, folder)
    info = _info(client, chat, "two.pdf").json()
    assert info["kind"] == "document"
    r = client.get(info["url"], params={"view": 1})
    policy = r.headers["content-security-policy"]
    assert policy.startswith("sandbox allow-scripts; default-src 'none'; script-src 'nonce-")
    nonce = policy.split("'nonce-")[1].split("'")[0]
    assert r.text.count("<script") == 1 and f'<script nonce="{nonce}">' in r.text
    again = client.get(info["url"], params={"view": 1}).headers["content-security-policy"]
    assert nonce not in again and "unsafe-inline" not in policy.split("style-src")[0]
    assert r.text.count("<img") == 2 and 'src="?page=2"' in r.text
    r = client.get(info["url"], params={"page": 2})
    assert r.headers["content-type"] == "image/png" and r.content.startswith(b"\x89PNG")
    assert client.get(info["url"], params={"page": 3}).status_code == 404
    assert client.get(info["url"]).content.startswith(b"%PDF")  # the file itself, as before

    url = _info(client, chat, "lease.docx").json()["url"]
    assert "Terms" in client.get(url, params={"view": 1}).text
    assert client.get(url, params={"page": 1}).status_code == 404
    url = _info(client, chat, "bad.xlsx").json()["url"]
    assert "damaged" in client.get(url, params={"view": 1}).text
    url = _info(client, chat, "a.html").json()["url"]
    assert client.get(url, params={"view": 1}).status_code == 404
    # A page that is opened passes Ctrl+P on; one a script fetches comes as it is.
    assert client.get(url).text == "<p>"
    assert "yudus:open-file" in client.get(url, headers={"Accept": "text/html,*/*"}).text
