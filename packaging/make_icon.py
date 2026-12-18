"""Render the app icon (frontend/public/favicon.svg) into backend/yudus_chat/icon.ico.

Pure Python, no imaging library: the icon is two rounded rectangles and a triangle, drawn
with 4x4 supersampling. Run it again only if the favicon changes:

    uv run python packaging/make_icon.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "backend" / "yudus_chat" / "icon.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256)
ACCENT = (0xD9, 0x77, 0x57)
BUBBLE = (0xF3, 0xF1, 0xEA)
SS = 4  # samples per axis


def in_round_rect(x: float, y: float, x0: float, y0: float, x1: float, y1: float, r: float):
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def in_tail(x: float, y: float) -> bool:
    # Triangle (10,21) (15,21) (10,25) in the 32-unit favicon space.
    return x >= 10 and 21 <= y <= 25 and (x - 10) / 5 + (y - 21) / 4 <= 1


def pixel(u: float, v: float) -> tuple[int, int, int, int] | None:
    if in_round_rect(u, v, 7, 11, 25, 21, 2) or in_tail(u, v):
        return (*BUBBLE, 255)
    if in_round_rect(u, v, 0, 0, 32, 32, 8):
        return (*ACCENT, 255)
    return None


def render(size: int) -> bytes:
    rows = []
    scale = 32 / size
    for py in range(size):
        row = bytearray(b"\x00")  # PNG filter: none
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(SS):
                for sx in range(SS):
                    c = pixel((px + (sx + 0.5) / SS) * scale, (py + (sy + 0.5) / SS) * scale)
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
