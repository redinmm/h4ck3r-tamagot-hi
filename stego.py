#!/usr/bin/env python3
"""
PNG steganography for H4CK3R T4M4G0TCH1.

Two formats are supported:

1. "compat" — the classic stylesuxx LSB format
   (https://stylesuxx.github.io/steganography/):
     - all odd R/G/B values are normalized to even;
     - each UTF-16 code unit becomes 8 bits (minimum);
     - one bit per R/G/B channel, row-major;
     - no password, no length header.

2. "extended" (TAMA v1) — header-based format with optional features:
     - payload can be text or an arbitrary file (filename is stored);
     - optional zlib compression;
     - optional password encryption: PBKDF2-HMAC-SHA256 + HMAC-SHA256
       counter-mode stream cipher + HMAC-SHA256 authentication tag;
     - 1..4 LSB bits per channel for higher capacity;
     - exact length, so no reliance on trailing NUL stripping.

Only PNG input is supported.  No third-party modules are needed.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import struct
import zlib
from dataclasses import dataclass

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class StegoError(Exception):
    """Raised for invalid images / messages."""


@dataclass
class Image:
    width: int
    height: int
    pixels: bytearray  # RGBA, 4 bytes per pixel, row-major


@dataclass
class EncodeResult:
    png: bytes
    binary: str
    used_bits: int
    capacity_bits: int


@dataclass
class DecodeResult:
    text: str
    raw_bytes: bytes          # all decoded bytes, including trailing zeroes
    message_bytes: bytes      # trailing zeroes stripped
    binary: str               # binary representation of message_bytes


@dataclass
class ExtendedEncodeResult:
    png: bytes
    used_bits: int
    capacity_bits: int
    header_bytes: int
    payload_bytes: int        # bytes stored after the header (ciphertext+tag or plain)
    encrypted: bool
    compressed: bool
    filename: str
    bpc: int


@dataclass
class ExtendedDecodeResult:
    data: bytes
    text: str
    filename: str
    encrypted: bool
    compressed: bool
    bpc: int
    header_bytes: int


@dataclass
class AnyDecodeResult:
    """Unified result for `decode_any` (compat and extended formats)."""
    data: bytes
    text: str
    filename: str
    encrypted: bool
    compressed: bool
    bpc: int
    mode: str                 # "compat" | "extended"
    raw_bytes: bytes
    binary: str


# --------------------------------------------------------------------------- #
# TAMA v1 extended format constants
# --------------------------------------------------------------------------- #

EXT_MAGIC = b"TAMAEXT1"
EXT_VERSION = 1
# magic(8) + version(1) + flags(1) + bpc(1) + reserved(1)
# + payload_len(4) + name_len(1) + iterations(4) + salt(16) + nonce(16)
EXT_FIXED_HEADER = 53
EXT_FLAG_ENCRYPTED = 0x01
EXT_FLAG_FILE = 0x02
EXT_FLAG_COMPRESSED = 0x04
EXT_TAG_SIZE = 32
EXT_MAX_NAME = 255
EXT_MAX_BPC = 4
PBKDF2_ITERATIONS = 120_000
PBKDF2_MIN_ITERATIONS = 10_000
PBKDF2_MAX_ITERATIONS = 2_000_000


# --------------------------------------------------------------------------- #
# PNG reading / writing (stdlib only)
# --------------------------------------------------------------------------- #

def _read_chunk(data: bytes, pos: int) -> tuple[bytes, bytes, int]:
    if pos + 12 > len(data):
        raise StegoError("Обрезанный PNG-файл")
    length = struct.unpack(">I", data[pos:pos + 4])[0]
    ctype = data[pos + 4:pos + 8]
    end = pos + 8 + length
    if end + 4 > len(data):
        raise StegoError("Обрезанный PNG-файл")
    payload = data[pos + 8:end]
    expected_crc = struct.unpack(">I", data[end:end + 4])[0]
    if zlib.crc32(ctype + payload) & 0xFFFFFFFF != expected_crc:
        raise StegoError(f"Повреждённый PNG: неверный CRC в {ctype.decode('latin-1')}")
    return ctype, payload, end + 4


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def load_png(data: bytes) -> Image:
    """Decode a non-interlaced 8-bit PNG into RGBA pixels."""
    if not data.startswith(PNG_SIGNATURE):
        raise StegoError("Это не PNG-файл (нужен именно PNG, не JPEG)")

    pos = 8
    ihdr = None
    palette = b""
    idat: list[bytes] = []

    while pos < len(data):
        ctype, payload, pos = _read_chunk(data, pos)
        if ctype == b"IHDR":
            ihdr = payload
        elif ctype == b"PLTE":
            palette = payload
        elif ctype == b"IDAT":
            idat.append(payload)
        elif ctype == b"IEND":
            break

    if ihdr is None or len(ihdr) != 13:
        raise StegoError("PNG без корректного IHDR")
    if not idat:
        raise StegoError("PNG без данных IDAT")

    width, height, depth, color_type, compression, filtering, interlace = \
        struct.unpack(">IIBBBBB", ihdr)

    if width == 0 or height == 0:
        raise StegoError("Пустое изображение")
    if depth != 8:
        raise StegoError(f"Поддерживается только 8-битный PNG (получено {depth} бит)")
    if interlace != 0:
        raise StegoError("Interlaced PNG не поддерживается — сохраните изображение без чередования")
    if compression != 0 or filtering != 0:
        raise StegoError("Неподдерживаемый метод сжатия/фильтрации PNG")

    src_channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if src_channels is None:
        raise StegoError(f"Неподдерживаемый color type PNG: {color_type}")
    if color_type == 3 and not palette:
        raise StegoError("PNG с палитрой без PLTE")

    try:
        raw = zlib.decompress(b"".join(idat))
    except zlib.error as exc:
        raise StegoError(f"Не удалось распаковать PNG: {exc}") from exc

    stride = width * src_channels
    if len(raw) < height * (stride + 1):
        raise StegoError("PNG содержит слишком мало данных")

    # Undo PNG filters row by row.
    out_rows: list[bytearray] = []
    prev = bytearray(stride)
    offset = 0
    for _ in range(height):
        filter_type = raw[offset]
        offset += 1
        row = bytearray(raw[offset:offset + stride])
        offset += stride
        if filter_type > 4:
            raise StegoError(f"Неизвестный тип фильтра PNG: {filter_type}")
        for x in range(stride):
            left = row[x - src_channels] if x >= src_channels else 0
            up = prev[x]
            upper_left = prev[x - src_channels] if x >= src_channels else 0
            if filter_type == 1:
                row[x] = (row[x] + left) & 0xFF
            elif filter_type == 2:
                row[x] = (row[x] + up) & 0xFF
            elif filter_type == 3:
                row[x] = (row[x] + ((left + up) // 2)) & 0xFF
            elif filter_type == 4:
                row[x] = (row[x] + _paeth(left, up, upper_left)) & 0xFF
        out_rows.append(row)
        prev = row

    # Convert every supported color type to RGBA.
    pixels = bytearray(width * height * 4)
    out_pos = 0
    for row in out_rows:
        for x in range(width):
            src = x * src_channels
            if color_type == 0:          # grayscale
                g = row[src]
                r = b = g
                a = 255
            elif color_type == 2:        # RGB
                r, g, b = row[src:src + 3]
                a = 255
            elif color_type == 3:        # palette
                idx = row[src] * 3
                if idx + 2 >= len(palette):
                    raise StegoError("Индекс палитры вне диапазона")
                r, g, b = palette[idx:idx + 3]
                a = 255
            elif color_type == 4:        # grayscale + alpha
                g = row[src]
                r = b = g
                a = row[src + 1]
            else:                        # RGBA
                r, g, b, a = row[src:src + 4]
            pixels[out_pos:out_pos + 4] = bytes((r, g, b, a))
            out_pos += 4

    return Image(width=width, height=height, pixels=pixels)


def _chunk(ctype: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + ctype
        + payload
        + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
    )


def save_png(image: Image) -> bytes:
    """Write an 8-bit RGBA PNG (filter type 0, no interlace)."""
    raw = bytearray()
    row_bytes = image.width * 4
    for y in range(image.height):
        raw.append(0)  # filter: None
        raw.extend(image.pixels[y * row_bytes:(y + 1) * row_bytes])
    ihdr = struct.pack(">IIBBBBB", image.width, image.height, 8, 6, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _chunk(b"IEND", b"")
    )


# --------------------------------------------------------------------------- #
# Encode / decode (the stylesuxx algorithm)
# --------------------------------------------------------------------------- #

def _utf16_units(text: str):
    """Mirror JavaScript's charCodeAt() (including surrogate pairs)."""
    for char in text:
        code = ord(char)
        if code > 0xFFFF:
            code -= 0x10000
            yield 0xD800 + (code >> 10)
            yield 0xDC00 + (code & 0x3FF)
        else:
            yield code


def encode(cover_png: bytes, message: str) -> EncodeResult:
    image = load_png(cover_png)

    # Step 1: normalize — make all R/G/B values even.
    for i in range(0, len(image.pixels), 4):
        for channel in range(3):
            if image.pixels[i + channel] & 1:
                image.pixels[i + channel] -= 1

    # Step 2: message -> bit string.
    bits: list[str] = []
    for unit in _utf16_units(message):
        bits.extend(format(unit, "b").zfill(8))

    capacity = image.width * image.height * 3
    if len(bits) > capacity:
        raise StegoError(
            f"Сообщение слишком длинное: {len(bits)} бит, "
            f"вмещается {capacity} бит. "
            f"Максимум ~{capacity // 8} символов."
        )

    # Step 3: one bit per R/G/B channel, row-major.
    for index, bit in enumerate(bits):
        pixel_offset = (index // 3) * 4 + (index % 3)
        image.pixels[pixel_offset] += 1 if bit == "1" else 0

    return EncodeResult(
        png=save_png(image),
        binary="".join(bits),
        used_bits=len(bits),
        capacity_bits=capacity,
    )


def _decode_compat_image(image: Image) -> DecodeResult:
    # Read the LSB of R/G/B channels and group into bytes.
    raw = bytearray()
    current = 0
    count = 0
    for i in range(0, len(image.pixels), 4):
        for channel in range(3):
            current = (current << 1) | (image.pixels[i + channel] & 1)
            count += 1
            if count == 8:
                raw.append(current)
                current = 0
                count = 0

    # The original site has no length header; unused capacity becomes NULs.
    message_bytes = raw.rstrip(b"\x00")
    try:
        text = message_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = message_bytes.decode("latin-1")

    return DecodeResult(
        text=text,
        raw_bytes=bytes(raw),
        message_bytes=message_bytes,
        binary="".join(f"{byte:08b}" for byte in message_bytes),
    )


def decode(stego_png: bytes) -> DecodeResult:
    return _decode_compat_image(load_png(stego_png))


# --------------------------------------------------------------------------- #
# TAMA v1 extended format
# --------------------------------------------------------------------------- #

def _channel_count(image: Image) -> int:
    return image.width * image.height * 3


def _bytes_to_bits(data: bytes) -> list[int]:
    return [(byte >> shift) & 1 for byte in data for shift in range(7, -1, -1)]


def _bits_to_bytes(bits) -> bytes:
    out = bytearray()
    for pos in range(0, len(bits) - 7, 8):
        value = 0
        for bit in bits[pos:pos + 8]:
            value = (value << 1) | (bit & 1)
        out.append(value)
    return bytes(out)


def _embed_header_bits(image: Image, bits: list[int]) -> None:
    total = _channel_count(image)
    if len(bits) > total:
        raise StegoError("Изображение слишком маленькое для заголовка TAMA")
    for index, bit in enumerate(bits):
        pixel = (index // 3) * 4 + (index % 3)
        image.pixels[pixel] = (image.pixels[pixel] & 0xFE) | (bit & 1)


def _embed_payload_bits(image: Image, start_channel: int, bits: list[int], bpc: int) -> None:
    mask = (1 << bpc) - 1
    total = _channel_count(image)
    channel = start_channel
    chunk = 0
    filled = 0
    for bit in bits:
        chunk = ((chunk << 1) | (bit & 1)) & mask
        filled += 1
        if filled == bpc:
            if channel >= total:
                raise StegoError("Недостаточно ёмкости изображения")
            pixel = (channel // 3) * 4 + (channel % 3)
            image.pixels[pixel] = (image.pixels[pixel] & ~mask) | chunk
            channel += 1
            chunk = 0
            filled = 0
    if filled:
        if channel >= total:
            raise StegoError("Недостаточно ёмкости изображения")
        pixel = (channel // 3) * 4 + (channel % 3)
        image.pixels[pixel] = (image.pixels[pixel] & ~mask) | (chunk << (bpc - filled))


def _read_header_bits(image: Image, nbits: int, start_channel: int = 0) -> list[int]:
    total = _channel_count(image)
    if start_channel + nbits > total:
        raise StegoError("Изображение обрезано: не хватает бит заголовка")
    bits: list[int] = []
    for index in range(start_channel, start_channel + nbits):
        pixel = (index // 3) * 4 + (index % 3)
        bits.append(image.pixels[pixel] & 1)
    return bits


def _read_payload_bits(image: Image, start_channel: int, nbits: int, bpc: int) -> list[int]:
    mask = (1 << bpc) - 1
    total = _channel_count(image)
    bits: list[int] = []
    channel = start_channel
    while len(bits) < nbits:
        if channel >= total:
            raise StegoError("Изображение обрезано: не хватает бит полезной нагрузки")
        pixel = (channel // 3) * 4 + (channel % 3)
        value = image.pixels[pixel] & mask
        for shift in range(bpc - 1, -1, -1):
            if len(bits) >= nbits:
                break
            bits.append((value >> shift) & 1)
        channel += 1
    return bits


def _safe_filename(name: str) -> tuple[str, bytes]:
    cleaned = os.path.basename(str(name or "").replace("\\", "/")).strip()
    raw = cleaned.encode("utf-8")
    while len(raw) > EXT_MAX_NAME:
        cleaned = cleaned[:-1]
        raw = cleaned.encode("utf-8")
    return cleaned, raw


def _pack_ext_header(flags: int, bpc: int, payload_len: int,
                     name_bytes: bytes, iterations: int,
                     salt: bytes, nonce: bytes) -> bytes:
    if len(name_bytes) > EXT_MAX_NAME:
        raise StegoError("Слишком длинное имя файла")
    if len(salt) != 16 or len(nonce) != 16:
        raise StegoError("Некорректный размер salt/nonce")
    return (
        EXT_MAGIC
        + bytes((EXT_VERSION, flags, bpc, 0))
        + struct.pack(">I", payload_len)
        + bytes((len(name_bytes),))
        + struct.pack(">I", iterations)
        + salt
        + nonce
    )


def _parse_ext_header(blob: bytes) -> dict:
    if len(blob) < EXT_FIXED_HEADER:
        raise StegoError("Слишком короткий заголовок TAMA")
    if blob[:8] != EXT_MAGIC:
        raise StegoError("Это не TAMA-контейнер")
    version = blob[8]
    if version != EXT_VERSION:
        raise StegoError(f"Неподдерживаемая версия TAMA: {version}")
    flags = blob[9]
    bpc = blob[10]
    if not 1 <= bpc <= EXT_MAX_BPC:
        raise StegoError(f"Некорректное число бит на канал: {bpc}")
    payload_len = struct.unpack(">I", blob[12:16])[0]
    name_len = blob[16]
    iterations = struct.unpack(">I", blob[17:21])[0]
    return {
        "flags": flags,
        "bpc": bpc,
        "payload_len": payload_len,
        "name_len": name_len,
        "iterations": iterations,
        "salt": blob[21:37],
        "nonce": blob[37:53],
    }


def _derive_keys(password: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    material = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations, dklen=64
    )
    return material[:32], material[32:]


def _xor_keystream(data: bytes, key: bytes, nonce: bytes) -> bytes:
    out = bytearray(len(data))
    counter = 0
    pos = 0
    while pos < len(data):
        block = hmac.new(
            key, nonce + struct.pack(">Q", counter), hashlib.sha256
        ).digest()
        take = min(len(block), len(data) - pos)
        for index in range(take):
            out[pos + index] = data[pos + index] ^ block[index]
        pos += take
        counter += 1
    return bytes(out)


def _auth_tag(mac_key: bytes, header: bytes, ciphertext: bytes) -> bytes:
    return hmac.new(mac_key, header + ciphertext, hashlib.sha256).digest()


def _decompress_limited(data: bytes, limit: int = 32 * 1024 * 1024) -> bytes:
    decompressor = zlib.decompressobj()
    try:
        out = decompressor.decompress(data, limit)
    except zlib.error as exc:
        raise StegoError(f"Не удалось распаковать данные: {exc}") from exc
    if decompressor.unconsumed_tail:
        raise StegoError("Распакованные данные слишком велики")
    out += decompressor.flush()
    if len(out) > limit:
        raise StegoError("Распакованные данные слишком велики")
    return out


def encode_extended(cover_png: bytes, data: bytes, *, password: str = "",
                    bpc: int = 1, filename: str = "",
                    compress: bool = True) -> ExtendedEncodeResult:
    """Embed arbitrary bytes into a PNG using the TAMA v1 format."""
    image = load_png(cover_png)
    try:
        bpc = int(bpc)
    except (TypeError, ValueError):
        raise StegoError("bpc должен быть целым числом 1..4")
    if not 1 <= bpc <= EXT_MAX_BPC:
        raise StegoError("bpc должен быть 1..4")

    if isinstance(data, str):
        data = data.encode("utf-8")
    elif isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    elif not isinstance(data, bytes):
        raise StegoError("payload должен быть bytes")

    safe_name, name_bytes = _safe_filename(filename)
    is_file = bool(safe_name)

    compressed = False
    payload = data
    if compress and data:
        candidate = zlib.compress(data, 6)
        if len(candidate) < len(data):
            payload = candidate
            compressed = True

    encrypted = bool(password)
    if encrypted:
        salt = os.urandom(16)
        nonce = os.urandom(16)
        iterations = PBKDF2_ITERATIONS
        enc_key, mac_key = _derive_keys(password, salt, iterations)
        payload = _xor_keystream(payload, enc_key, nonce)
    else:
        salt = b"\x00" * 16
        nonce = b"\x00" * 16
        iterations = 0
        mac_key = b""

    flags = 0
    if encrypted:
        flags |= EXT_FLAG_ENCRYPTED
    if is_file:
        flags |= EXT_FLAG_FILE
    if compressed:
        flags |= EXT_FLAG_COMPRESSED

    header = _pack_ext_header(
        flags, bpc, len(payload), name_bytes, iterations, salt, nonce
    ) + name_bytes
    stored = payload
    if encrypted:
        stored = payload + _auth_tag(mac_key, header, payload)

    header_bits = len(header) * 8
    total = _channel_count(image)
    if header_bits > total:
        raise StegoError("Изображение слишком маленькое для заголовка TAMA")
    capacity = (total - header_bits) * bpc
    if len(stored) * 8 > capacity:
        raise StegoError(
            f"Данные слишком большие: нужно {len(stored) * 8} бит, "
            f"доступно {capacity} бит (bpc={bpc}). "
            f"Максимум ~{capacity // 8} байт в этом режиме."
        )

    _embed_header_bits(image, _bytes_to_bits(header))
    _embed_payload_bits(image, header_bits, _bytes_to_bits(stored), bpc)

    return ExtendedEncodeResult(
        png=save_png(image),
        used_bits=header_bits + len(stored) * 8,
        capacity_bits=capacity,
        header_bytes=len(header),
        payload_bytes=len(stored),
        encrypted=encrypted,
        compressed=compressed,
        filename=safe_name,
        bpc=bpc,
    )


def _decode_extended_image(image: Image, password: str = "") -> ExtendedDecodeResult:
    total = _channel_count(image)
    if total < EXT_FIXED_HEADER * 8:
        raise StegoError("Изображение слишком маленькое для TAMA-заголовка")

    fixed = _bits_to_bytes(_read_header_bits(image, EXT_FIXED_HEADER * 8))
    meta = _parse_ext_header(fixed)

    name_len = meta["name_len"]
    name_bits = (
        _read_header_bits(image, name_len * 8, EXT_FIXED_HEADER * 8)
        if name_len else []
    )
    name_bytes = _bits_to_bytes(name_bits)
    filename = name_bytes.decode("utf-8", "replace")
    header = fixed + name_bytes
    header_bits = len(header) * 8
    if header_bits > total:
        raise StegoError("Повреждён заголовок TAMA (имя файла не помещается)")

    encrypted = bool(meta["flags"] & EXT_FLAG_ENCRYPTED)
    is_file = bool(meta["flags"] & EXT_FLAG_FILE)
    compressed = bool(meta["flags"] & EXT_FLAG_COMPRESSED)

    stored_len = meta["payload_len"] + (EXT_TAG_SIZE if encrypted else 0)
    capacity = (total - header_bits) * meta["bpc"]
    if stored_len * 8 > capacity:
        raise StegoError("Повреждён TAMA-заголовок: длина больше ёмкости изображения")

    stored_bits = _read_payload_bits(
        image, header_bits, stored_len * 8, meta["bpc"]
    )
    stored = _bits_to_bytes(stored_bits)
    if len(stored) != stored_len:
        raise StegoError("Не удалось прочитать все данные")

    if encrypted:
        if not password:
            raise StegoError("Изображение зашифровано. Введите пароль.")
        iterations = meta["iterations"]
        if not PBKDF2_MIN_ITERATIONS <= iterations <= PBKDF2_MAX_ITERATIONS:
            raise StegoError("Некорректные параметры шифрования (iterations)")
        enc_key, mac_key = _derive_keys(password, meta["salt"], iterations)
        ciphertext = stored[:-EXT_TAG_SIZE]
        tag = stored[-EXT_TAG_SIZE:]
        expected = _auth_tag(mac_key, header, ciphertext)
        if not hmac.compare_digest(tag, expected):
            raise StegoError("Неверный пароль или повреждённые данные")
        data = _xor_keystream(ciphertext, enc_key, meta["nonce"])
    else:
        data = stored

    if compressed:
        data = _decompress_limited(data)

    if is_file:
        text = ""
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("latin-1")

    return ExtendedDecodeResult(
        data=data,
        text=text,
        filename=filename,
        encrypted=encrypted,
        compressed=compressed,
        bpc=meta["bpc"],
        header_bytes=len(header),
    )


def decode_extended(stego_png: bytes, password: str = "") -> ExtendedDecodeResult:
    return _decode_extended_image(load_png(stego_png), password)


def _is_extended_image(image: Image) -> bool:
    total = _channel_count(image)
    if total < EXT_FIXED_HEADER * 8:
        return False
    fixed = _bits_to_bytes(_read_header_bits(image, EXT_FIXED_HEADER * 8))
    if fixed[:8] != EXT_MAGIC or fixed[8] != EXT_VERSION:
        return False
    bpc = fixed[10]
    if not 1 <= bpc <= EXT_MAX_BPC:
        return False
    name_len = fixed[16]
    header_bits = (EXT_FIXED_HEADER + name_len) * 8
    if header_bits > total:
        return False
    payload_len = struct.unpack(">I", fixed[12:16])[0]
    encrypted = bool(fixed[9] & EXT_FLAG_ENCRYPTED)
    stored_len = payload_len + (EXT_TAG_SIZE if encrypted else 0)
    return stored_len * 8 <= (total - header_bits) * bpc


def is_extended(stego_png: bytes) -> bool:
    return _is_extended_image(load_png(stego_png))


def decode_any(stego_png: bytes, password: str = "", mode: str = "auto") -> AnyDecodeResult:
    normalized = str(mode or "auto").lower()
    if normalized not in ("auto", "compat", "extended"):
        raise StegoError("mode должен быть auto, compat или extended")
    image = load_png(stego_png)
    if normalized == "compat" or (
        normalized == "auto" and not _is_extended_image(image)
    ):
        result = _decode_compat_image(image)
        return AnyDecodeResult(
            data=result.message_bytes,
            text=result.text,
            filename="",
            encrypted=False,
            compressed=False,
            bpc=1,
            mode="compat",
            raw_bytes=result.raw_bytes,
            binary=result.binary,
        )

    result = _decode_extended_image(image, password)
    return AnyDecodeResult(
        data=result.data,
        text=result.text,
        filename=result.filename,
        encrypted=result.encrypted,
        compressed=result.compressed,
        bpc=result.bpc,
        mode="extended",
        raw_bytes=result.data,
        binary="".join(f"{byte:08b}" for byte in result.data),
    )


def analyze(png: bytes) -> dict:
    """Return image dimensions and capacity estimates for both formats."""
    image = load_png(png)
    total = _channel_count(image)
    header_bits = EXT_FIXED_HEADER * 8
    return {
        "width": image.width,
        "height": image.height,
        "channels": total,
        "capacity_compat_bytes": total // 8,
        "capacity_extended_bytes": {
            str(bpc): max(0, (total - header_bits) * bpc // 8)
            for bpc in range(1, EXT_MAX_BPC + 1)
        },
        "header_bytes": EXT_FIXED_HEADER,
        "has_alpha": any(
            image.pixels[index + 3] != 255
            for index in range(0, len(image.pixels), 4)
        ),
    }
