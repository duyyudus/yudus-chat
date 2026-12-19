"""Render the app icon into backend/yudus_chat/icon.ico.

The icon is the YS logo in a speech bubble. Sizes up to 32 px use the same simplified mark as
frontend/public/favicon.svg; larger ones have thinner strokes and the logo's two fine lines.

Pure Python, no imaging library: plain shapes drawn with 4x4 supersampling. Run it again only
if the icon changes, and keep the favicon in step:

    uv run python packaging/make_icon.py
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "backend" / "yudus_chat" / "icon.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256)
SIMPLE_UP_TO = 32  # px; the fine lines blur below this
ACCENT = (0xD9, 0x77, 0x57)
BUBBLE = (0xF3, 0xF1, 0xEA)
INK = (0x4D, 0x4E, 0x50)
SS = 4  # samples per axis
UNITS = 512  # the favicon's viewBox

Point = tuple[float, float]


def in_round_rect(x: float, y: float, x0: float, y0: float, x1: float, y1: float, r: float):
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def in_tail(x: float, y: float) -> bool:
    # Triangle (140,384) (236,384) (140,464).
    return x >= 140 and y >= 384 and (x - 140) / 96 + (y - 384) / 80 <= 1


def in_line(x: float, y: float, a: Point, b: Point, width: float) -> bool:
    """A straight stroke with round caps."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)
    t = min(max(t, 0), 1)
    return math.hypot(x - a[0] - t * dx, y - a[1] - t * dy) <= width / 2


def in_ess(x: float, y: float, width: float) -> bool:
    """The S: (132,345) (195,345) (292,123) (352,123), round caps and mitred corners."""
    h = width / 2
    if in_line(x, y, (132, 345), (195, 345), width) and x <= 195 - h:
        return True
    if in_line(x, y, (292, 123), (352, 123), width) and x >= 292 + h:
        return True
    if not 123 - h <= y <= 345 + h:
        return False
    # Signed distance from the diagonal, positive to its right.
    d = ((x - 195) * 222 + (y - 345) * 97) / math.hypot(97, 222)
    if abs(d) <= h:
        return True
    # What is left of the two bars between their straight part and the diagonal.
    lower = d < 0 and x >= 132 and y >= 345 - h
    upper = d > 0 and x <= 352 and y <= 123 + h
    return lower or upper


def pixel(u: float, v: float, simple: bool) -> tuple[int, int, int] | None:
    # Into the logo's own coordinates, where its centre is (242, 234).
    scale, width = (1.06, 38) if simple else (0.98, 29)
    x, y = (u - 256) / scale + 242, (v - 230) / scale + 234
    if in_ess(x, y, width):
        return INK
    if in_line(x, y, (132, 123), (222, 267), width):
        return ACCENT
    if not simple:
        if in_line(x, y, (317, 163), (235, 353), 11):
            return INK
        if in_line(x, y, (177, 120), (230, 206), 11):
            return ACCENT
    if in_round_rect(u, v, 60, 76, 452, 384, 52) or in_tail(u, v):
        return BUBBLE
    if in_round_rect(u, v, 0, 0, UNITS, UNITS, 128):
        return ACCENT
    return None


def render(size: int) -> bytes:
    rows = []
    scale = UNITS / size
    simple = size <= SIMPLE_UP_TO
    for py in range(size):
        row = bytearray(b"\x00")  # PNG filter: none
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(SS):
                for sx in range(SS):
                    u = (px + (sx + 0.5) / SS) * scale
                    v = (py + (sy + 0.5) / SS) * scale
                    c = pixel(u, v, simple)
                    if c:
                        for i in range(3):
                            acc[i] += c[i]
                        acc[3] += 1
            n = acc[3]
            if n:
                row += bytes((acc[0] // n, acc[1] // n, acc[2] // n, 255 * n // (SS * SS)))
            else:
                row += b"\x00\x00\x00\x00"
        rows.append(bytes(row))
    return png(size, b"".join(rows))


def png(size: int, raw: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def ico(images: list[tuple[int, bytes]]) -> bytes:
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in images:
        dim = 0 if size >= 256 else size
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b"".join(data for _, data in images)


if __name__ == "__main__":
    OUT.write_bytes(ico([(s, render(s)) for s in SIZES]))
    print(f"wrote {OUT}")
