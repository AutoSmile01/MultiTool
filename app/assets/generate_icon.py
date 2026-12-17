"""Generate a flat geometric 2x2 modular toolkit icon (.ico, .png, .svg) for MultiTool.
Strictly flat #080c14 rounded square + #3b82f6 geometric lines. Zero external deps."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ASSETS_DIR = Path(__file__).resolve().parent


def _rect_segments(x0: float, y0: float, x1: float, y1: float) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    return [
        ((x0, y0), (x1, y0)),
        ((x1, y0), (x1, y1)),
        ((x1, y1), (x0, y1)),
        ((x0, y1), (x0, y0)),
    ]


def _diamond_segments(cx: float, cy: float, r: float) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    top = (cx, cy - r)
    right = (cx + r, cy)
    bot = (cx, cy + r)
    left = (cx - r, cy)
    return [(top, right), (right, bot), (bot, left), (left, top)]


# 3 aligned modular squares + 1 rotated diamond module (top-right)
SEGMENTS: list[tuple[tuple[float, float], tuple[float, float]]] = [
    *_rect_segments(0.22, 0.22, 0.44, 0.44),
    *_diamond_segments(0.67, 0.33, 0.13),
    *_rect_segments(0.22, 0.56, 0.44, 0.78),
    *_rect_segments(0.56, 0.56, 0.78, 0.78),
]


def _dist_to_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    abx = bx - ax
    aby = by - ay
    ab2 = abx * abx + aby * aby
    if ab2 <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * abx + (py - ay) * aby) / ab2
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return math.hypot(px - (ax + t * abx), py - (ay + t * aby))


def _render_rgba(size: int) -> bytearray:
    buf = bytearray(size * size * 4)
    half = 0.47
    rad = 0.14
    px_step = 1.0 / size
    aa = 1.35 * px_step
    stroke_r = 0.032 if size >= 32 else 0.042

    bg_r, bg_g, bg_b = 8.0, 12.0, 20.0
    fg_r, fg_g, fg_b = 59.0, 130.0, 246.0

    idx = 0
    for y in range(size):
        v = (y + 0.5) / size
        cy = abs(v - 0.5) - (half - rad)
        for x in range(size):
            u = (x + 0.5) / size
            cx = abs(u - 0.5) - (half - rad)
            qx = cx if cx > 0.0 else 0.0
            qy = cy if cy > 0.0 else 0.0
            inside = cx if cx > cy else cy
            if inside > 0.0:
                inside = 0.0
            sdf = math.hypot(qx, qy) + inside - rad
            bg_a = 0.5 - sdf / aa
            if bg_a <= 0.0:
                idx += 4
                continue
            if bg_a > 1.0:
                bg_a = 1.0

            min_d = 1e9
            for (ax, ay), (bx, by) in SEGMENTS:
                d = _dist_to_segment(u, v, ax, ay, bx, by)
                if d < min_d:
                    min_d = d

            fg_a = (stroke_r - min_d) / aa + 0.5
            if fg_a < 0.0:
                fg_a = 0.0
            elif fg_a > 1.0:
                fg_a = 1.0

            buf[idx] = int(round(bg_r * (1.0 - fg_a) + fg_r * fg_a))
            buf[idx + 1] = int(round(bg_g * (1.0 - fg_a) + fg_g * fg_a))
            buf[idx + 2] = int(round(bg_b * (1.0 - fg_a) + fg_b * fg_a))
            buf[idx + 3] = int(round(bg_a * 255.0))
            idx += 4

    return buf


def _encode_png(rgba: bytearray, size: int) -> bytes:
    stride = size * 4
    raw = b"".join(b"\x00" + bytes(rgba[y * stride : (y + 1) * stride]) for y in range(size))

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, level=9))
        + chunk(b"IEND", b"")
    )


def build_ico(sizes: list[int]) -> bytes:
    frames: list[tuple[int, bytes]] = []
    for sz in sizes:
        rgba = _render_rgba(sz)
        frames.append((sz, _encode_png(rgba, sz)))

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = []
    blobs = []
    for sz, png_bytes in frames:
        w_byte = 0 if sz >= 256 else sz
        h_byte = 0 if sz >= 256 else sz
        entries.append(
            struct.pack("<BBBBHHII", w_byte, h_byte, 0, 0, 1, 32, len(png_bytes), offset)
        )
        blobs.append(png_bytes)
        offset += len(png_bytes)

    return header + b"".join(entries) + b"".join(blobs)


def build_svg() -> str:
    lines = "\n".join(
        f'  <line x1="{a[0]*256:.2f}" y1="{a[1]*256:.2f}" x2="{b[0]*256:.2f}" y2="{b[1]*256:.2f}" '
        f'stroke="#3b82f6" stroke-width="16" stroke-linecap="round" stroke-linejoin="round"/>'
        for a, b in SEGMENTS
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <rect x="8" y="8" width="240" height="240" rx="36" fill="#080c14"/>
{lines}
</svg>
"""


def main() -> None:
    png_256 = _encode_png(_render_rgba(256), 256)
    (ASSETS_DIR / "icon.png").write_bytes(png_256)
    ico_bytes = build_ico([16, 24, 32, 48, 64, 128, 256])
    (ASSETS_DIR / "icon.ico").write_bytes(ico_bytes)
    (ASSETS_DIR / "icon.svg").write_text(build_svg(), encoding="utf-8")
    print("Generated flat modular icon.ico, icon.png, icon.svg")


if __name__ == "__main__":
    main()
