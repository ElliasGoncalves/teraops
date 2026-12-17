"""Render the TeraOps PNG icons (same design as web/public/icons/icon.svg). Standard library only.

Usage: python scripts/make-icons.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "web" / "public" / "icons"
SS = 4  # supersampling factor per axis

BG = (0x14, 0x24, 0x3A)
BLUE = (0x33, 0x8C, 0xED)
AQUA = (0x00, 0xA8, 0x88)
LINE = (0xE8, 0xEE, 0xF6)
WHITE = (0xFF, 0xFF, 0xFF)


def in_round_rect(x, y, x0, y0, w, h, r):
    if not (x0 <= x <= x0 + w and y0 <= y <= y0 + h):
        return False
    cx = min(max(x, x0 + r), x0 + w - r)
    cy = min(max(y, y0 + r), y0 + h - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def dist_to_segment(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    qx, qy = ax + t * dx, ay + t * dy
    return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5


def shapes(mono: bool):
    """Shapes in the 64x64 design space: (kind, params, colour)."""
    bars = [(13, 36, 8, 15, BLUE), (28, 26, 8, 25, BLUE), (43, 16, 8, 35, AQUA)]
    line = [(12, 28), (25, 19), (36, 23), (52, 11)]
    out = []
    for x, y, w, h, c in bars:
        out.append(("rect", (x, y, w, h, 2), WHITE if mono else c))
    out.append(("line", (line, 1.5), WHITE if mono else LINE))
    return out


def colour_at(x, y, background, mono, inset):
    """Colour at a design-space point; None means transparent."""
    # Map through the inset (maskable icons keep content inside the safe zone).
    sx = (x - inset) * 64 / (64 - 2 * inset)
    sy = (y - inset) * 64 / (64 - 2 * inset)
    colour = None
    if background == "rounded" and in_round_rect(x, y, 0, 0, 64, 64, 14):
        colour = BG
    elif background == "full":
        colour = BG
    for kind, params, c in shapes(mono):
        if kind == "rect":
            bx, by, w, h, r = params
            if in_round_rect(sx, sy, bx, by, w, h, r):
                colour = c
        else:
            pts, half = params
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                if dist_to_segment(sx, sy, ax, ay, bx, by) <= half:
                    colour = c
                    break
    return colour


def render(size: int, background: str, mono: bool = False, inset: float = 0.0) -> bytes:
    rows = []
    for py in range(size):
        row = bytearray([0])
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(SS):
                for sx in range(SS):
                    x = (px + (sx + 0.5) / SS) * 64 / size
                    y = (py + (sy + 0.5) / SS) * 64 / size
                    c = colour_at(x, y, background, mono, inset)
                    if c is not None:
                        acc[0] += c[0]
                        acc[1] += c[1]
                        acc[2] += c[2]
                        acc[3] += 255
            n = SS * SS
            alpha = acc[3] // n
            if alpha:
                covered = acc[3] // 255
                row += bytes([acc[0] // covered, acc[1] // covered, acc[2] // covered, alpha])
            else:
                row += b"\x00\x00\x00\x00"
        rows.append(bytes(row))
    return png(size, size, b"".join(rows))


def png(w: int, h: int, raw: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "icon-192.png").write_bytes(render(192, "rounded"))
    (OUT / "icon-512.png").write_bytes(render(512, "rounded"))
    (OUT / "maskable-512.png").write_bytes(render(512, "full", inset=9.0))
    (OUT / "badge-96.png").write_bytes(render(96, "none", mono=True))
    print("icons written to", OUT)


if __name__ == "__main__":
    main()
