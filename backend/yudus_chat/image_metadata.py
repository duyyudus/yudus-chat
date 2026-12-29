"""Pictures without what cameras and programs write into them: where and when a photo was taken,
with what device, by whom, and previews of it. The model needs none of that, and its server may
be someone else's, so only a copy without it is sent. The stored file stays as it is.

The parts of the file that hold it are left out; the picture itself isn't encoded again, so
nothing of it is lost. Kept are the colour profile and which way up the picture is.
"""

from __future__ import annotations

import base64
import binascii
import re
import struct
from collections.abc import Iterator

_PNG = b"\x89PNG\r\n\x1a\n"
# Text, times, EXIF, and what follows the picture. Everything else, private chunks too, may only
# stay if it is needed to show it.
_PNG_KEEP = {
    *(b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"cHRM", b"gAMA", b"iCCP", b"sBIT", b"sRGB"),
    *(b"cICP", b"mDCV", b"cLLI", b"bKGD", b"pHYs", b"acTL", b"fcTL", b"fdAT"),
}
_GIF_LOOPS = (b"\x21\xff\x0bNETSCAPE2.0", b"\x21\xff\x0bANIMEXTS1.0")
_WEBP_KEEP = {b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"ICCP"}
# In a JPEG's picture data, FF is followed by 00 or a restart marker; anything else ends it. Every
# run of FF matches, whatever follows (`_marker` looks at that): a search that failed on a long run
# would start again at each byte of it.
_FF = re.compile(rb"\xff++(?:[\x00\xd0-\xd7]|(.)|\Z)", re.DOTALL)
_DATA_URL = re.compile(r"data:image/[\w.+-]+;base64,")


def without_metadata(data: bytes) -> bytes:
    """A JPEG, PNG, WebP or GIF without its metadata. A damaged one ends where it can't be
    followed any more. Anything else comes back as it is."""
    if data.startswith(b"\xff\xd8"):
        return _jpeg(data)
    if data.startswith(_PNG):
        return _png(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _webp(data)
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return _gif(data)
    return data


def clean_url(url: str) -> str:
    """The same for a picture in a `data:` address."""
    m = _DATA_URL.match(url)
    if not m:
        return url
    try:
        raw = base64.b64decode(url[m.end() :], validate=True)
    except (binascii.Error, ValueError):
        return url
    clean = without_metadata(raw)
    return url if clean == raw else m[0] + base64.b64encode(clean).decode()


# --- which way up ----------------------------------------------------------------------


def _orientation(tiff: bytes) -> int:
    """The orientation in EXIF data, 1 (as it is) if there is none."""
    tiff = tiff.removeprefix(b"Exif\0\0")
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None:
        return 1
    try:
        (at,) = struct.unpack_from(order + "I", tiff, 4)
        (count,) = struct.unpack_from(order + "H", tiff, at)
        for i in range(count):
            tag, kind, _, value = struct.unpack_from(order + "HHIH", tiff, at + 2 + 12 * i)
            if tag == 0x0112 and kind == 3:
                return value if 1 <= value <= 8 else 1
    except struct.error:
        pass
    return 1


def _exif(orientation: int) -> bytes:
    """EXIF data that says only that."""
    return b"MM\0*" + struct.pack(">IHHHIHHI", 8, 1, 0x0112, 3, 1, orientation, 0, 0)


# --- the formats -----------------------------------------------------------------------


def _marker(data: bytes, at: int) -> re.Match[bytes] | None:
    """The next marker from `at` on, its kind as group 1."""
    return next((m for m in _FF.finditer(data, at) if m[1]), None)


def _jpeg(data: bytes) -> bytes:
    kept: list[bytes] = []
    turned = 1
    at = 2
    while m := _marker(data, at):
        marker, at = m[1][0], m.end()
        if marker == 0xD9:  # the end; phones put more pictures and even videos after it
            kept.append(b"\xff\xd9")
            break
        if marker == 0x01:  # has no content
            continue
        size = int.from_bytes(data[at : at + 2], "big")
        if size < 2 or at + size > len(data):
            break
        body = data[at + 2 : at + size]
        at += size
        if marker == 0xE1 and body.startswith(b"Exif\0"):
            turned = max(turned, _orientation(body))
        if marker == 0xE0 and body.startswith(b"JFIF\0") and len(body) >= 14:
            body = body[:12] + b"\0\0"  # 0 by 0: without the preview that can follow
        elif marker == 0xEE and body.startswith(b"Adobe"):
            body = body[:12]  # how colours are stored
        elif (0xE0 <= marker <= 0xEF or marker == 0xFE) and not (  # FE is a comment
            marker == 0xE2 and body.startswith(b"ICC_PROFILE\0")
        ):
            continue
        kept.append(bytes([0xFF, marker]) + (len(body) + 2).to_bytes(2, "big") + body)
        if marker == 0xDA:  # the picture's data follows, up to the next marker
            end = _marker(data, at)
            kept.append(data[at : end.start() if end else len(data)])
            if end is None:
                break
            at = end.start()
    if turned > 1:
        body = b"Exif\0\0" + _exif(turned)
        after = 1 if kept and kept[0].startswith(b"\xff\xe0") else 0  # JFIF comes first
        kept.insert(after, b"\xff\xe1" + (len(body) + 2).to_bytes(2, "big") + body)
    return b"\xff\xd8" + b"".join(kept)


def _png_chunk(kind: bytes, body: bytes) -> bytes:
    return (
        len(body).to_bytes(4, "big") + kind + body + struct.pack(">I", binascii.crc32(kind + body))
    )


def _png(data: bytes) -> bytes:
    kept: list[bytes] = []
    turned = 1
    at = len(_PNG)
    while at + 8 <= len(data):
        size, kind = int.from_bytes(data[at : at + 4], "big"), data[at + 4 : at + 8]
        end = at + 12 + size
        if end > len(data):
            break
        if kind == b"eXIf":
            turned = _orientation(data[at + 8 : at + 8 + size])
        elif kind in _PNG_KEEP:
            kept.append(data[at:end])
        at = end
        if kind == b"IEND":
            break
    if turned > 1 and kept:
        kept.insert(1, _png_chunk(b"eXIf", _exif(turned)))
    return _PNG + b"".join(kept)


def _riff_chunks(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    at = 12
    end = min(len(data), 8 + int.from_bytes(data[4:8], "little"))
    while at + 8 <= end:
        size = int.from_bytes(data[at + 4 : at + 8], "little")
        if at + 8 + size > end:
            break
        yield data[at : at + 4], data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2


def _webp(data: bytes) -> bytes:
    kept: list[tuple[bytes, bytes]] = []
    turned = 1
    for kind, body in _riff_chunks(data):
        if kind == b"EXIF":
            turned = _orientation(body)
        elif kind in _WEBP_KEEP:
            kept.append((kind, body))
    if turned > 1:
        kept.append((b"EXIF", _exif(turned)))
    out = b""
    for kind, body in kept:
        if kind == b"VP8X" and body:
            # Its flags say which parts there are: 8 for EXIF, 4 for XMP.
            body = bytes([body[0] & ~0x0C | (0x08 if turned > 1 else 0)]) + body[1:]
        out += kind + len(body).to_bytes(4, "little") + body + b"\0" * (len(body) % 2)
    return b"RIFF" + (len(out) + 4).to_bytes(4, "little") + b"WEBP" + out


def _gif(data: bytes) -> bytes:
    def table(flags: int) -> int:
        return 3 << ((flags & 7) + 1) if flags & 0x80 else 0

    def blocks(at: int) -> int:
        """Where the data blocks that begin at `at` end."""
        while at < len(data) and data[at]:
            at += data[at] + 1
        return at + 1

    if len(data) < 13:
        return data
    at = 13 + table(data[10])
    kept = [data[:at]]
    while at < len(data):
        start = at
        if data[at] == 0x2C and at + 10 <= len(data):  # a picture
            at = blocks(at + 10 + table(data[at + 9]) + 1)
            kept.append(data[start:at])
        elif data[at] == 0x21 and at + 2 <= len(data):
            at = blocks(at + 2)
            # How long a picture shows, and that they repeat, each without anything added to it.
            # Not comments, text or XMP.
            timing = data[start : start + 3] == b"\x21\xf9\x04"
            loops = (
                data[start : start + 14] in _GIF_LOOPS and data[start + 14 : start + 16] == b"\3\1"
            )
            if (timing or loops) and at <= len(data):  # not one that is cut off
                kept.append(data[start : start + (7 if timing else 18)] + b"\0")
        else:
            break
    return b"".join(kept) + b"\x3b"
