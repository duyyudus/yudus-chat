"""PDF, Word, Excel and PowerPoint files as a page for the preview pane.

Plain HTML without scripts: routes/preview.py sends it with a policy that allows none but the
app's own, nor anything from the network, since the files can come from anywhere. PDF pages are
pictures, loaded as they scroll into view. Word files keep their structure and pictures
(mammoth), Excel files show as grids. Slides show what is on them, not how it is laid out: the
page says so.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator
from html import escape
from io import BytesIO
from typing import Any

from . import documents
from .chat_files import IMAGE_TYPES
from .documents import DocumentError

MAX_ROWS = 1000  # per sheet
MAX_COLUMNS = 60
MAX_PICTURES = 30 * 1024 * 1024  # in one page, before base64

_STYLE = """
:root { color-scheme: light }
* { box-sizing: border-box }
body { margin: 0; background: #f3f3f1; color: #1c1c1a;
  font: 14px/1.55 "Segoe UI", system-ui, sans-serif; overflow-wrap: anywhere }
img { max-width: 100%; height: auto }
table { border-collapse: collapse }
td, th { border: 1px solid #d6d6d0; padding: 3px 8px; vertical-align: top; text-align: left }
.note { margin: 0; padding: 8px 16px; font-size: 12px; color: #63635d }
.paper td p { margin: 2px 0 }
.pages { display: flex; flex-direction: column; gap: 14px; padding: 14px }
.pages img { display: block; width: 100%; background: #fff; box-shadow: 0 1px 4px #0003 }
.paper { max-width: 820px; margin: 14px auto; padding: 48px 56px; background: #fff;
  box-shadow: 0 1px 4px #0003 }
@media (max-width: 640px) { .paper { margin: 0; padding: 24px 20px } }
.slide { margin: 14px; padding: 20px 24px; background: #fff; box-shadow: 0 1px 4px #0003 }
.slide > small { color: #63635d }
.slide p, .slide h2 { margin: 6px 0; white-space: pre-wrap }
.slide table { margin: 10px 0 }
.slide img { max-height: 320px; margin: 8px 0; display: block }
.speaker { margin-top: 14px; padding-top: 10px; border-top: 1px solid #d6d6d0; color: #63635d;
  white-space: pre-wrap }
.book > input { position: absolute; opacity: 0 }
.tabs { display: flex; flex-wrap: wrap; gap: 4px; padding: 8px 10px; background: #e7e7e3 }
.tabs label { padding: 3px 12px; border-radius: 6px; cursor: pointer; font-size: 13px }
.sheet { display: none }
.sheet table { width: max-content; background: #fff; font-size: 13px;
  font-variant-numeric: tabular-nums }
.sheet td { white-space: pre-wrap; max-width: 420px; overflow-wrap: break-word }
.sheet th { background: #f3f3f1; color: #63635d; font-weight: 400; text-align: center }
.sheet td.n { text-align: right; white-space: nowrap }
.sheet td.f { color: #63635d; font-style: italic }
"""

_NUMBER = re.compile(r"-?\d+(\.\d+)?(e[+-]?\d+)?%?", re.I)


def page(name: str, raw: bytes) -> str:
    """The file as an HTML page. Raises DocumentError."""
    kind = documents.kind_of(name)
    if kind == "pdf":
        body = _pdf(raw)
    else:
        documents.check(name, raw)
        try:
            body = {"docx": _word, "xlsx": _workbook, "pptx": _deck}[kind or ""](raw)
        except DocumentError:
            raise
        except Exception as exc:  # broken files raise all sorts of exceptions
            raise DocumentError("This file is damaged and can't be read") from exc
    return _html(body)


def message(text: str) -> str:
    return _html(f'<p class="note">{escape(text)}</p>')


def _html(body: str) -> str:
    return (
        '<!doctype html><html><head><meta charset="utf-8"><title>Preview</title>'
        # A link would open in a new tab, which the sandbox forbids: nothing happens, rather than
        # the pane showing another site.
        '<base target="_blank">'
        f"<style>{_STYLE}</style></head><body>{body}</body></html>"
    )


def _pdf(raw: bytes) -> str:
    # Sizes are known before a picture is there, so the page doesn't jump while scrolling.
    images = "".join(
        f'<img src="?page={n}" loading="lazy" alt="Page {n}" width="{w:.0f}" height="{h:.0f}">'
        for n, (w, h) in enumerate(documents.pdf_sizes(raw), 1)
    )
    return f'<div class="pages">{images}</div>'


def _word(raw: bytes) -> str:
    import mammoth

    left = MAX_PICTURES

    def picture(image: Any) -> dict[str, str]:
        nonlocal left
        with image.open() as f:
            data = f.read(left + 1)
        if len(data) > left or not image.content_type.startswith("image/"):
            return {"src": "", "alt": "[picture not shown]"}
        left -= len(data)
        return {"src": _data_url(image.content_type, data)}

    html = mammoth.convert_to_html(
        BytesIO(raw),
        convert_image=mammoth.images.img_element(picture),
        style_map="p[style-name='Title'] => h1:fresh\np[style-name='Subtitle'] => h3:fresh",
        external_file_access=False,
    ).value
    if not html:
        return '<p class="note">This file is empty.</p>'
    return f'<div class="paper">{html}</div>'


def _data_url(kind: str, data: bytes) -> str:
    return f"data:{escape(kind)};base64," + base64.b64encode(data).decode()


def _workbook(raw: bytes) -> str:
    from openpyxl.utils import get_column_letter

    inputs, tabs, sheets, rules = [], [], [], []
    for i, s in enumerate(documents.workbook(raw, MAX_ROWS, looks=True)):
        # Radio buttons switch sheets without a script.
        inputs.append(f'<input type="radio" name="s" id="t{i}"{"" if i else " checked"}>')
        name = escape(s.name) + (" (hidden)" if s.hidden else "")
        tabs.append(f'<label for="t{i}">{name}</label>')
        rules.append(
            f"#t{i}:checked ~ .s{i} {{ display: block }}"
            f"#t{i}:checked ~ .tabs [for=t{i}] {{ background: #fff }}"
            f"#t{i}:focus-visible ~ .tabs [for=t{i}] {{ outline: 2px solid #4a7dd6 }}"
        )
        width = min(s.width, MAX_COLUMNS)
        notes = []
        if s.cut:
            notes.append(f"Only the first {len(s.rows):,} rows are shown.")
        if s.width > width:
            notes.append(f"Only the first {width} of {s.width} columns are shown.")
        if any(c[:1] == "=" for _, cells in s.rows for c in cells):
            notes.append("Formulas shown as such can't be calculated here. A spreadsheet app can.")
        if not s.rows and not s.cut:
            notes.append("This sheet is empty.")
        head = "".join(f"<th>{get_column_letter(c)}</th>" for c in range(1, width + 1))
        rows = "".join(
            f"<tr><th>{n}</th>"
            + "".join(_grid_cell(c, s.looks.get((n, k))) for k, c in enumerate(cells[:width], 1))
            + "<td></td>" * (width - len(cells))
            + "</tr>"
            for n, cells in s.rows
        )
        grid = f"<table><tr><th></th>{head}</tr>{rows}</table>" if s.rows else ""
        note = f'<p class="note">{" ".join(notes)}</p>' if notes else ""
        sheets.append(f'<div class="sheet s{i}">{note}{grid}</div>')
    return (
        f'<style>{"".join(rules)}</style><div class="book">{"".join(inputs)}'
        f'<div class="tabs">{"".join(tabs)}</div>{"".join(sheets)}</div>'
    )


def _grid_cell(text: str, look: str | None = None) -> str:
    style = f' style="{look}"' if look else ""
    if m := _NUMBER.fullmatch(text):
        if m[1] and len(m[1]) > 5 and not m[2]:  # more than 4 decimals
            short = f"{float(text.rstrip('%')):.4f}" + "%" * text.endswith("%")
            return f'<td class="n" title="{text}"{style}>{short}</td>'
        return f'<td class="n"{style}>{text}</td>'
    # A formula shows itself when the file was never calculated.
    return f"<td{' class="f"' if text[:1] == '=' else ''}{style}>{escape(text)}</td>"


def _deck(raw: bytes) -> str:
    left = MAX_PICTURES
    out = ['<p class="note">What is on the slides, not their layout.</p>']
    for slide in documents.slides(raw):
        parts = [f"<small>Slide {slide.number}{' (hidden)' if slide.hidden else ''}</small>"]
        for item in slide.items:
            if item.picture is not None:
                name, data = item.picture
                kind = IMAGE_TYPES.get("." + name.rpartition(".")[2].lower())
                if kind and len(data) <= left:
                    left -= len(data)
                    alt = escape(item.text, quote=True)
                    parts.append(f'<img src="{_data_url(kind, data)}" alt="{alt}">')
                    continue
            parts.append(_item(item.text))
        if slide.notes:
            parts.append(f'<div class="speaker">Speaker notes: {escape(slide.notes)}</div>')
        out.append(f'<section class="slide">{"".join(parts)}</section>')
    return "".join(out)


def _item(text: str) -> str:
    """A shape's text as documents.py writes it: a title, table rows, or lines."""
    if text.startswith("# "):
        return f"<h2>{escape(text[2:])}</h2>"
    return "".join(_table_or_lines(text.split("\n")))


def _table_or_lines(lines: list[str]) -> Iterator[str]:
    rows: list[str] = []
    for line in [*lines, None]:
        if line is not None and line.startswith("| ") and line.endswith(" |"):
            cells = "".join(f"<td>{escape(c)}</td>" for c in line[2:-2].split(" | "))
            rows.append(f"<tr>{cells}</tr>")
            continue
        if rows:
            yield f"<table>{''.join(rows)}</table>"
            rows = []
        if line is not None:
            yield f"<p>{escape(line)}</p>"
