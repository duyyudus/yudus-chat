"""Pictures go to the model without their metadata, but look the same."""

from __future__ import annotations

import base64
import io
import time

import pytest
from PIL import Image, ImageCms, ImageOps, PngImagePlugin

from yudus_chat import image_metadata
from yudus_chat.agent_loop import images_message
from yudus_chat.chat_store import Attachment, now
from yudus_chat.generation import user_content
from yudus_chat.image_metadata import clean_url, without_metadata

MARK = b"SECRETMARK"


def picture(mode: str = "RGB") -> Image.Image:
    im = Image.new("RGB", (40, 24), "white")
    im.paste((200, 30, 30), (0, 0, 12, 10))
    im.paste((20, 30, 200), (25, 12, 40, 24))
    return im.convert(mode)


def exif(turned: int = 6) -> Image.Exif:
    e = Image.Exif()
    e[0x010F] = MARK.decode()
    e[0x0112] = turned
    e.get_ifd(0x8825)[1] = "N"
    return e


def saved(kind: str, turned: int = 6, **kw: object) -> bytes:
    out = io.BytesIO()
    im = picture("P" if kind == "GIF" else "RGB")
    if kind != "GIF":
        kw["exif"] = exif(turned)
        kw["icc_profile"] = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    if kind == "PNG":
        info = PngImagePlugin.PngInfo()
        info.add_text("Author", MARK.decode())
        info.add_itxt("XML:com.adobe.xmp", MARK.decode())
        kw["pnginfo"] = info
    elif kind == "GIF":
        kw |= {"comment": MARK, "save_all": True, "loop": 0, "duration": 50}
        kw["append_images"] = [picture().rotate(180).convert("P")]
    else:
        kw["xmp"] = b"<x>" + MARK + b"</x>"
    im.save(out, kind, **kw)
    return out.getvalue()


CASES = {
    "jpeg": lambda: saved("JPEG", comment=MARK),
    "progressive": lambda: saved("JPEG", progressive=True, restart_marker_blocks=1),
    "png": lambda: saved("PNG"),
    "webp": lambda: saved("WEBP"),
    "webp lossless": lambda: saved("WEBP", lossless=True),
    "gif": lambda: saved("GIF"),
}


@pytest.mark.parametrize("case", CASES)
def test_only_the_metadata_goes(case: str) -> None:
    raw = CASES[case]()
    assert MARK in raw
    clean = without_metadata(raw)
    assert MARK not in clean
    a, b = Image.open(io.BytesIO(raw)), Image.open(io.BytesIO(clean))
    assert b.info.get("icc_profile") == a.info.get("icc_profile")
    assert getattr(a, "n_frames", 1) == getattr(b, "n_frames", 1)
    for n in range(getattr(a, "n_frames", 1)):
        a.seek(n)
        b.seek(n)
        assert ImageOps.exif_transpose(a).tobytes() == ImageOps.exif_transpose(b).tobytes()
        assert a.info.get("duration") == b.info.get("duration")
    left = b.getexif()
    assert dict(left) == ({} if case == "gif" else {0x0112: 6}) and not left.get_ifd(0x8825)
    assert without_metadata(clean) == clean


def test_no_orientation_is_added() -> None:
    clean = without_metadata(saved("JPEG", turned=1))
    assert b"Exif" not in clean


def test_what_follows_the_picture_goes() -> None:
    for kind in ("JPEG", "PNG", "WEBP", "GIF"):
        assert MARK not in without_metadata(saved(kind) + MARK)


def test_damaged_and_other_files() -> None:
    for kind in ("JPEG", "PNG", "WEBP", "GIF"):
        raw = saved(kind)
        for n in range(0, len(raw), 7):
            without_metadata(raw[:n])  # doesn't fail
    assert without_metadata(b"png") == b"png"
    assert clean_url("https://a.example/b.png") == "https://a.example/b.png"
    assert clean_url("data:image/png;base64,aGk=") == "data:image/png;base64,aGk="


def segment(marker: int, body: bytes) -> bytes:
    return bytes([0xFF, marker]) + (len(body) + 2).to_bytes(2, "big") + body


def test_long_runs_in_a_jpeg_take_no_time() -> None:
    n = 1_000_000  # far too slow if each byte of a run is looked at again for every one before it
    scan = b"\xff\xd8" + segment(0xDA, b"")
    started = time.perf_counter()
    for end in (b"\x00\xff\xd9", b"\xd0\xff\xd9", b""):
        raw = scan + b"\xff" * n + end
        assert without_metadata(raw) == raw
        without_metadata(b"\xff\xd8" + b"\xff" * n + end)
    assert time.perf_counter() - started < 5


def test_previews_in_a_jpeg_go() -> None:
    raw = saved("JPEG", turned=1)
    at = raw.index(b"JFIF\0")
    size = int.from_bytes(raw[at - 2 : at], "big")
    body = raw[at : at + 12] + b"\x04\x02" + (MARK * 3)[:24]
    raw = raw[: at - 4] + segment(0xE0, body) + segment(0xEE, b"Adobe" + bytes(7) + MARK)
    raw += saved("JPEG", turned=1)[at - 2 + size :]
    clean = without_metadata(raw)
    assert MARK not in clean and body[:12] + b"\0\0" in clean
    assert b"Adobe" + bytes(7) in clean
    Image.open(io.BytesIO(clean)).load()


def test_a_part_longer_than_the_file_goes() -> None:
    webp = saved("WEBP")
    inside = webp + b"ANMF" + (500).to_bytes(4, "little") + b"x"
    inside = inside[:4] + (len(inside) - 8).to_bytes(4, "little") + inside[8:]
    assert without_metadata(inside + MARK * 60) == without_metadata(webp)
    png = saved("PNG")
    cut = png[: png.index(b"IEND") - 4]
    clean = without_metadata(cut + (5000).to_bytes(4, "big") + b"IDAT" + MARK)
    assert clean == without_metadata(cut)


def test_which_way_up_with_a_prefix_in_a_png() -> None:
    tiff = image_metadata._exif(6)
    png = without_metadata(saved("PNG", turned=1))
    at = png.index(b"IDAT") - 4
    raw = png[:at] + image_metadata._png_chunk(b"eXIf", b"Exif\0\0" + tiff) + png[at:]
    assert Image.open(io.BytesIO(without_metadata(raw))).getexif()[0x0112] == 6


def test_nothing_is_added_to_a_gifs_loop() -> None:
    raw = saved("GIF")
    at = raw.index(b"NETSCAPE2.0") + 11
    assert raw[at : at + 2] == b"\3\1" and raw[at + 4] == 0
    more = raw[: at + 4] + bytes([len(MARK)]) + MARK + raw[at + 4 :]
    assert without_metadata(more) == without_metadata(raw)
    assert Image.open(io.BytesIO(without_metadata(more))).info["loop"] == 0
    # One that is cut off goes whole.
    start = at - 14
    for end in range(start + 1, start + 19):
        assert without_metadata(raw[:end]) == raw[:start] + b"\x3b"


def test_pictures_written_into_a_message() -> None:
    url = "data:image/jpeg;base64," + base64.b64encode(saved("JPEG")).decode()
    part = {"type": "image_url", "image_url": {"url": url, "detail": "low"}}
    [sent] = user_content([part], vision=True)
    assert sent["image_url"] == {"url": clean_url(url), "detail": "low"} != part["image_url"]
    assert part["image_url"]["url"] == url  # the message stays as it was


def test_both_ways_to_the_model() -> None:
    raw = saved("JPEG")
    a = Attachment("1", "c", "a.jpg", "image/jpeg", len(raw), raw, now())
    attached = user_content([a.meta()], {"1": a}, vision=True)
    url = "data:image/jpeg;base64," + base64.b64encode(raw).decode()
    for parts in (attached, images_message([("c1", [url])])["content"]):
        [sent] = [p["image_url"]["url"] for p in parts if p["type"] == "image_url"]
        got = base64.b64decode(sent.split(",")[1])
        assert got == without_metadata(raw) and MARK not in got
    assert a.data == raw  # the stored one stays
