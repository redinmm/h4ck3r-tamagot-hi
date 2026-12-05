"""Тесты PNG LSB-стеганографии (стандартная библиотека, без pytest)."""

import struct
import sys
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import stego  # noqa: E402


def _chunk(ctype: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + ctype
        + payload
        + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
    )


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def make_png(width: int, height: int, rows: list[bytes], filters=None,
             color_type: int = 6) -> bytes:
    """Build a PNG, optionally using all five PNG filter types."""
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    filters = filters or [0] * height
    raw = bytearray()
    previous = bytes(width * channels)
    for y, row in enumerate(rows):
        filter_type = filters[y % len(filters)]
        filtered = bytearray()
        for x, value in enumerate(row):
            left = row[x - channels] if x >= channels else 0
            up = previous[x]
            upper_left = previous[x - channels] if x >= channels else 0
            if filter_type == 0:
                encoded = value
            elif filter_type == 1:
                encoded = value - left
            elif filter_type == 2:
                encoded = value - up
            elif filter_type == 3:
                encoded = value - ((left + up) // 2)
            else:
                encoded = value - _paeth(left, up, upper_left)
            filtered.append(encoded & 0xFF)
        raw.append(filter_type)
        raw.extend(filtered)
        previous = row

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (
        stego.PNG_SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _chunk(b"IEND", b"")
    )


def sample_rgba(width: int, height: int) -> list[bytes]:
    rows = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            row.extend((
                (x * 13 + y * 7) % 256,
                (x * 29 + y * 11) % 256,
                (x * 17 + y * 3) % 256,
                255,
            ))
        rows.append(bytes(row))
    return rows


class StegoTests(unittest.TestCase):
    def test_roundtrip_ascii(self):
        cover = make_png(32, 32, sample_rgba(32, 32))
        message = "Hello, H4CK3R! Recon console 123"
        result = stego.encode(cover, message)
        decoded = stego.decode(result.png)
        self.assertEqual(decoded.text, message)
        self.assertEqual(result.used_bits, len(message) * 8)

    def test_roundtrip_with_all_png_filters(self):
        cover = make_png(24, 10, sample_rgba(24, 10), filters=[0, 1, 2, 3, 4])
        message = "filters test"
        decoded = stego.decode(stego.encode(cover, message).png)
        self.assertEqual(decoded.text, message)

    def test_roundtrip_rgb_without_alpha(self):
        rows = []
        for y in range(8):
            row = bytearray()
            for x in range(8):
                row.extend(((x * 30) % 256, (y * 30) % 256, (x + y) % 256))
            rows.append(bytes(row))
        cover = make_png(8, 8, rows, color_type=2)
        decoded = stego.decode(stego.encode(cover, "rgb").png)
        self.assertEqual(decoded.text, "rgb")

    def test_normalization_and_bit_order(self):
        rows = [
            bytes((5, 7, 9, 255)),
            bytes((10, 11, 12, 255)),
            bytes((1, 2, 3, 255)),
        ]
        cover = make_png(3, 1, rows)
        result = stego.encode(cover, "A")  # 01000001
        image = stego.load_png(result.png)
        channels = []
        for i in range(0, len(image.pixels), 4):
            channels.extend(image.pixels[i + c] & 1 for c in range(3))
        self.assertEqual(channels[:8], [0, 1, 0, 0, 0, 0, 0, 1])
        self.assertEqual(stego.decode(result.png).text, "A")

    def test_capacity_error(self):
        cover = make_png(1, 1, [bytes((10, 20, 30, 255))])
        with self.assertRaises(stego.StegoError):
            stego.encode(cover, "A")

    def test_empty_message(self):
        cover = make_png(4, 4, sample_rgba(4, 4))
        result = stego.encode(cover, "")
        self.assertEqual(result.used_bits, 0)
        self.assertEqual(stego.decode(result.png).text, "")

    def test_site_compatible_bits(self):
        cover = make_png(8, 1, sample_rgba(8, 1))
        result = stego.encode(cover, "AB")
        self.assertEqual(result.binary, "0100000101000010")


class ExtendedStegoTests(unittest.TestCase):
    def setUp(self):
        self.cover = make_png(64, 64, sample_rgba(64, 64))

    def test_extended_text_roundtrip(self):
        message = "TAMA v1: секретное сообщение " * 4
        result = stego.encode_extended(self.cover, message.encode("utf-8"), bpc=1)
        self.assertTrue(result.compressed)
        decoded = stego.decode_extended(result.png)
        self.assertEqual(decoded.text, message)
        self.assertEqual(decoded.bpc, 1)
        self.assertEqual(decoded.filename, "")

    def test_extended_file_roundtrip(self):
        payload = bytes(range(256)) * 3
        result = stego.encode_extended(
            self.cover, payload, bpc=2, filename="dump.bin", compress=False
        )
        self.assertFalse(result.compressed)
        decoded = stego.decode_extended(result.png)
        self.assertEqual(decoded.data, payload)
        self.assertEqual(decoded.filename, "dump.bin")
        self.assertEqual(decoded.bpc, 2)

    def test_extended_encrypted_roundtrip_and_wrong_password(self):
        payload = b"top secret payload" * 5
        result = stego.encode_extended(
            self.cover, payload, password="correct horse", bpc=1
        )
        self.assertTrue(result.encrypted)
        decoded = stego.decode_extended(result.png, password="correct horse")
        self.assertEqual(decoded.data, payload)
        with self.assertRaises(stego.StegoError):
            stego.decode_extended(result.png, password="wrong")
        with self.assertRaises(stego.StegoError):
            stego.decode_extended(result.png, password="")

    def test_extended_bpc4_and_auto_detection(self):
        payload = b"BPC4" * 100
        result = stego.encode_extended(self.cover, payload, bpc=4)
        auto = stego.decode_any(result.png)
        self.assertEqual(auto.mode, "extended")
        self.assertEqual(auto.data, payload)
        self.assertEqual(auto.bpc, 4)

    def test_compat_auto_detection(self):
        result = stego.encode(self.cover, "compat message")
        auto = stego.decode_any(result.png)
        self.assertEqual(auto.mode, "compat")
        self.assertEqual(auto.text, "compat message")

    def test_capacity_error_extended(self):
        small = make_png(4, 4, sample_rgba(4, 4))
        with self.assertRaises(stego.StegoError):
            stego.encode_extended(small, b"x" * 200, bpc=1)

    def test_tampered_ciphertext_fails_authentication(self):
        result = stego.encode_extended(
            self.cover, b"authenticated data", password="pw", bpc=1
        )
        image = stego.load_png(result.png)
        # Flip one payload bit (header occupies the first 53*8 channels).
        image.pixels[4 * 200] ^= 1
        tampered = stego.save_png(image)
        with self.assertRaises(stego.StegoError):
            stego.decode_extended(tampered, password="pw")

    def test_analyze_capacities(self):
        info = stego.analyze(self.cover)
        self.assertEqual(info["width"], 64)
        self.assertEqual(info["height"], 64)
        capacities = [info["capacity_extended_bytes"][str(bpc)] for bpc in range(1, 5)]
        self.assertEqual(capacities, sorted(capacities))
        self.assertLess(capacities[0], info["capacity_compat_bytes"])
        self.assertGreater(capacities[3], info["capacity_compat_bytes"])


if __name__ == "__main__":
    unittest.main()
