#!/usr/bin/env python3
"""Генератор фона для LightDM в стиле H4CK3R T4M4G0TCH1 / Cyberpunk 2077.

Только стандартная библиотека: вручную рисует PNG (RGB, без фильтров) и
использует встроенный 5x7-шрифт, чтобы не зависеть от PIL и системных шрифтов.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

WIDTH = 1920
HEIGHT = 1080
OUTPUT = Path(__file__).resolve().parents[1] / "assets" / "greeter-background.png"

FONT: dict[str, list[str]] = {
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "C": ["01111", "10000", "10000", "10000", "10000", "10000", "01111"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "G": ["01111", "10000", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "/": ["00001", "00001", "00010", "00100", "01000", "10000", "10000"],
    " ": ["00000"] * 7,
}


def clamp(value: float) -> int:
    return max(0, min(255, int(value)))


def blank_canvas() -> list[bytearray]:
    rows: list[bytearray] = []
    center_x, center_y = WIDTH / 2, HEIGHT / 2
    max_dist = (center_x ** 2 + center_y ** 2) ** 0.5

    for y in range(HEIGHT):
        row = bytearray(WIDTH * 3)
        for x in range(WIDTH):
            gradient = 1.0 - (0.35 * x / WIDTH + 0.65 * y / HEIGHT)
            r = 5 + 10 * gradient
            g = 10 + 16 * gradient
            b = 13 + 18 * gradient

            if (x + y) % 120 < 2:
                r += 16
                g += 14
                b += 2
            if x % 96 < 1 or y % 96 < 1:
                g += 7
                b += 9
            if y % 3 == 0:
                r *= 0.82
                g *= 0.82
                b *= 0.82

            dist = ((x - center_x) ** 2 + (y - center_y) ** 2) ** 0.5
            vignette = 1.0 - 0.38 * (dist / max_dist) ** 2
            index = x * 3
            row[index] = clamp(r * vignette)
            row[index + 1] = clamp(g * vignette)
            row[index + 2] = clamp(b * vignette)
        rows.append(row)
    return rows


def blend(rows: list[bytearray], x: int, y: int, color: tuple[int, int, int], alpha: float) -> None:
    if not (0 <= x < WIDTH and 0 <= y < HEIGHT):
        return
    index = x * 3
    for channel in range(3):
        old = rows[y][index + channel]
        rows[y][index + channel] = clamp(old * (1 - alpha) + color[channel] * alpha)


def draw_text(
    rows: list[bytearray],
    text: str,
    x: int,
    y: int,
    scale: int,
    color: tuple[int, int, int],
    alpha: float = 1.0,
) -> None:
    cursor = x
    for char in text.upper():
        glyph = FONT.get(char, FONT[" "])
        for gy, bits in enumerate(glyph):
            for gx, bit in enumerate(bits):
                if bit != "1":
                    continue
                for sy in range(scale):
                    for sx in range(scale):
                        blend(rows, cursor + gx * scale + sx, y + gy * scale + sy, color, alpha)
        cursor += 6 * scale


def draw_outline(
    rows: list[bytearray],
    x: int,
    y: int,
    width: int,
    height: int,
    color: tuple[int, int, int],
    alpha: float = 0.6,
) -> None:
    for i in range(width):
        blend(rows, x + i, y, color, alpha)
        blend(rows, x + i, y + height, color, alpha)
    for i in range(height):
        blend(rows, x, y + i, color, alpha)
        blend(rows, x + width, y + i, color, alpha)


def write_png(path: Path, rows: list[bytearray]) -> None:
    raw = b"".join(b"\x00" + bytes(row) for row in rows)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def main() -> None:
    rows = blank_canvas()
    yellow = (252, 238, 10)
    cyan = (0, 240, 255)
    red = (255, 0, 60)

    # Мягкое свечение за основным заголовком.
    for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
        draw_text(rows, "H4CK3R T4M4G0TCH1", 132 + dx, 410 + dy, 8, cyan, 0.16)
    draw_text(rows, "H4CK3R T4M4G0TCH1", 132, 410, 8, yellow, 0.95)

    draw_text(rows, "RENEGADE // SECURE ACCESS", 134, 492, 4, cyan, 0.85)
    draw_text(rows, "AUTHORIZED TERMINAL ONLY", 134, 548, 3, red, 0.75)

    # Рамки-акценты в углах в стиле 2077.
    draw_outline(rows, 60, 60, 220, 120, yellow, 0.45)
    draw_outline(rows, WIDTH - 280, HEIGHT - 180, 220, 120, cyan, 0.35)
    for y in range(HEIGHT - 8, HEIGHT):
        for x in range(WIDTH):
            blend(rows, x, y, yellow, 0.35)

    write_png(OUTPUT, rows)
    print(f"Готово: {OUTPUT} ({OUTPUT.stat().st_size} байт)")


if __name__ == "__main__":
    main()
