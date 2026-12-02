"""Fast multi-threaded 8-bit PNG writer using zlib and NumPy.

Splits the image into row strips, applies the PNG Sub filter and raw deflate in parallel threads,
and stitches the resulting zlib stream using adler32_combine so output is standard, deterministic
PNG data without single-threaded libpng bottlenecks.
"""
from concurrent.futures import ThreadPoolExecutor
import os
import struct
import zlib

import numpy as np

# Exact linear-to-sRGB quantization thresholds matching round(srgb(x) * 255).
_MIDS = (np.arange(255, dtype=np.float64) + 0.5) / 255.0
_SRGB_THRESH = np.where(_MIDS <= 0.04045, _MIDS / 12.92, ((_MIDS + 0.055) / 1.055) ** 2.4).astype(np.float32)

_ADLER_BASE = 65521
_IDAT_CRC = zlib.crc32(b'IDAT')


def _adler32_combine(a1, a2, len2):
    """Combine Adler-32 checksums of two adjacent buffers where the second has length `len2`."""
    s1_1, s2_1 = a1 & 0xFFFF, (a1 >> 16) & 0xFFFF
    s1_2, s2_2 = a2 & 0xFFFF, (a2 >> 16) & 0xFFFF
    s1 = (s1_1 + s1_2 - 1) % _ADLER_BASE
    s2 = (s2_1 + s2_2 + (len2 % _ADLER_BASE) * (s1_1 - 1)) % _ADLER_BASE
    return (s2 << 16) | s1


def _zlib_header(level):
    if level <= 1:
        return b'\x78\x01'
    if level <= 5:
        return b'\x78\x5e'
    if level == 6:
        return b'\x78\x9c'
    return b'\x78\xda'


def _chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(data, zlib.crc32(tag)) & 0xFFFFFFFF)


def _encode_png(path, width, height, channels, strip_fn, *, srgb_chunk=False, level=1, workers=None):
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid PNG dimensions: {width}x{height}")
    if channels not in (1, 3, 4):
        raise ValueError(f"Unsupported PNG channel count: {channels}")

    color_type = {1: 0, 3: 2, 4: 6}[channels]
    stride = width * channels
    # Fixed strip count per height keeps output byte-identical across machines/CPU counts.
    strips = min(16, max(1, height // 256))
    bounds = [i * height // strips for i in range(strips + 1)]
    worker_count = min(strips, max(1, (os.cpu_count() or 1) if workers is None else workers))

    def encode_strip(idx):
        r0, r1 = bounds[idx], bounds[idx + 1]
        rows = r1 - r0
        slab = np.ascontiguousarray(strip_fn(r0, r1), dtype=np.uint8).reshape(rows, stride)
        raw = np.empty((rows, stride + 1), dtype=np.uint8)
        raw[:, 0] = 1  # PNG Sub filter
        raw[:, 1:1 + channels] = slab[:, :channels]
        if width > 1:
            np.subtract(slab[:, channels:], slab[:, :-channels], out=raw[:, 1 + channels:])
        view = memoryview(raw).cast('B')
        adler = zlib.adler32(view)
        co = zlib.compressobj(level, zlib.DEFLATED, -15)
        data = co.compress(view) + co.flush(zlib.Z_FINISH if idx == strips - 1 else zlib.Z_SYNC_FLUSH)
        if idx == 0:
            data = _zlib_header(level) + data
        crc = zlib.crc32(data, _IDAT_CRC) & 0xFFFFFFFF
        return data, adler, len(view), crc

    if worker_count <= 1 or strips == 1:
        parts = [encode_strip(i) for i in range(strips)]
    else:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            parts = list(pool.map(encode_strip, range(strips)))

    adler = parts[0][1]
    for _, part_adler, nbytes, _ in parts[1:]:
        adler = _adler32_combine(adler, part_adler, nbytes)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, color_type, 0, 0, 0)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n')
        f.write(_chunk(b'IHDR', ihdr))
        if srgb_chunk:
            f.write(_chunk(b'sRGB', b'\x00'))
        for idx, (data, _, _, crc) in enumerate(parts):
            if idx == strips - 1:
                trailer = struct.pack('>I', adler)
                crc = zlib.crc32(trailer, crc) & 0xFFFFFFFF
                f.write(struct.pack('>I', len(data) + 4) + b'IDAT')
                f.write(data)
                f.write(trailer)
                f.write(struct.pack('>I', crc))
            else:
                f.write(struct.pack('>I', len(data)) + b'IDAT')
                f.write(data)
                f.write(struct.pack('>I', crc))
        f.write(_chunk(b'IEND', b''))


def _float_to_u8(src, linear_to_srgb):
    if linear_to_srgb:
        safe = np.where(np.isnan(src), np.float32(0.0), src)
        return np.searchsorted(_SRGB_THRESH, safe, side='right').astype(np.uint8)
    clipped = np.clip(src, np.float32(0.0), np.float32(1.0))
    clipped[np.isnan(clipped)] = np.float32(0.0)
    np.multiply(clipped, np.float32(255.0), out=clipped)
    np.add(clipped, np.float32(0.5), out=clipped)
    return clipped.astype(np.uint8)


def write_png_u8(path, pixels, *, srgb_chunk=False, bottom_up=False, level=1, workers=None):
    """Write an 8-bit `(H, W)` or `(H, W, C)` uint8 array to an 8-bit PNG file."""
    arr = np.asarray(pixels, dtype=np.uint8)
    if arr.ndim == 2:
        arr = arr[..., None]
    if arr.ndim != 3:
        raise ValueError(f"Expected 2D or 3D pixel array, got shape {arr.shape}")
    height, width, channels = arr.shape

    def strip(r0, r1):
        return arr[height - r1:height - r0][::-1] if bottom_up else arr[r0:r1]

    _encode_png(path, width, height, channels, strip, srgb_chunk=srgb_chunk, level=level, workers=workers)


def write_png_float(path, pixels, size, *, linear_to_srgb=False, srgb_chunk=False, bottom_up=True, level=1, workers=None):
    """Quantize linear or display float32 pixels to 8-bit RGB and write a PNG file."""
    width, height = size
    arr = np.asarray(pixels, dtype=np.float32)
    if arr.ndim == 0:
        arr = arr.reshape(1)
    elif arr.ndim == 2:
        arr = arr[..., None]

    if arr.ndim < 3:
        const_u8 = np.broadcast_to(_float_to_u8(arr[:3], linear_to_srgb), (3,))

        def strip(r0, r1):
            return np.broadcast_to(const_u8, (r1 - r0, width, 3))
    elif arr.ndim == 3:
        if arr.shape[:2] != (height, width):
            raise ValueError(f"Pixel shape {arr.shape[:2]} does not match size {(height, width)}")

        def strip(r0, r1):
            src = arr[height - r1:height - r0][::-1] if bottom_up else arr[r0:r1]
            u8 = _float_to_u8(src[..., :3] if src.shape[-1] >= 3 else src, linear_to_srgb)
            if u8.shape[-1] == 1:
                u8 = np.broadcast_to(u8, (r1 - r0, width, 3))
            return u8
    else:
        raise ValueError(f"Unsupported pixel array dimensions: {arr.ndim}")

    _encode_png(path, width, height, 3, strip, srgb_chunk=srgb_chunk, level=level, workers=workers)
