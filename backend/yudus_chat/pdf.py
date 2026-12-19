"""Text from PDFs, for `fetch_page` and for files attached to a message."""

from __future__ import annotations

import logging
import time
from io import BytesIO

MAX_PDF_BYTES = 20 * 1024 * 1024
PDF_SECONDS = 15.0  # pypdf is slow on long documents; what was read by then is used


def extract_pdf(raw: bytes) -> tuple[str, str]:
    """(title, text) from a PDF, each page under a `[PDF page n of m]` line.

    Raises RuntimeError with a message for the model or the user when there is nothing to read.
    """
    from pypdf import PdfReader
    from pypdf.errors import FileNotDecryptedError

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # it warns about every small defect
    deadline = time.monotonic() + PDF_SECONDS
    parts: list[str] = []
    failed = 0
    # Broken files raise all sorts of exceptions from deep inside pypdf, hence the broad excepts.
    try:
        reader = PdfReader(BytesIO(raw))  # also opens files encrypted with an empty password
        total = len(reader.pages)
    except FileNotDecryptedError as exc:
        raise RuntimeError("This PDF is protected with a password") from exc
    except Exception as exc:
        raise RuntimeError("This PDF is damaged and can't be read") from exc
    try:
        title = " ".join(_clean((reader.metadata and reader.metadata.title) or "").split())[:200]
    except Exception:
        title = ""
    done = 0
    while done < total and time.monotonic() < deadline:
        done += 1
        try:
            text = _clean(reader.pages[done - 1].extract_text()).strip()
        except Exception:
            failed += 1
            continue
        if text:
            parts.append(f"[PDF page {done} of {total}]\n{text}")
    if not parts:
        if failed:
            raise RuntimeError("This PDF is damaged and can't be read")
        if done < total:
            raise RuntimeError("This PDF took too long to read")
        raise RuntimeError("This PDF has no text, only images (probably a scan)")
    if failed:
        parts.append(f"[{failed} of the PDF's pages could not be read]")
    if done < total:
        parts.append(f"[Only the first {done} of {total} PDF pages were read: it took too long]")
    return title, "\n\n".join(parts)


def _clean(text: str) -> str:
    """Without NULs and lone surrogates, which odd PDF fonts produce and JSON or SQLite refuse."""
    return text.replace("\0", "").encode("utf-8", "replace").decode("utf-8")
