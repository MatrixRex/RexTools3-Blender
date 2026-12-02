"""Texture dilation (padding) for Copy Textures, like Substance Painter's export padding.

Every texel the objects' UVs don't cover takes the colour of the nearest texel they do cover, so mipmaps and
filtering never pull background colour in at UV seams. Covered texels are left exactly as they are.

The slow part, finding the nearest covered texel for every texel, depends only on the UVs and the image size, so
it is worked out once as an index map (index_map) and cached: every texture of a material reuses it, and so does
the next export while the UVs stay the same. The map comes from jump flooding on the GPU when there is one
(texture_dilate_gpu), else from numpy: first on a grid COARSE times smaller, then refined at full size (exact
within 8 px of every island, off by at most a few px far out in the gaps), split over threads.

Applying a map (dilate_pixels) is one gather, cheap enough to run in worker threads. Images are read and written
through OpenImageIO, which Blender ships.
"""
import hashlib
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

_BIG = np.iinfo(np.int32).max
_COARSE = 4
_CACHE_BYTES = 512 * 1024 * 1024
_cache = OrderedDict()
_gpu_failed = False


class IndexMap:
    """Nearest covered texel of every texel, as a flat index into the image (rows top-down)."""
    __slots__ = ("index", "used", "filled", "nbytes")

    def __init__(self, index, used):
        self.index = index
        self.used = used
        self.filled = float((~used).mean())
        self.nbytes = index.nbytes + used.nbytes


def uv_triangles(objects, depsgraph):
    """UV triangles (N, 3, 2) of the evaluated meshes, from each mesh's active render UV map."""
    tris = []
    for obj in objects:
        if obj.type != 'MESH':
            continue
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            layer = next((l for l in mesh.uv_layers if l.active_render), mesh.uv_layers.active)
            if not layer:
                continue
            mesh.calc_loop_triangles()
            loops = np.empty(len(mesh.loop_triangles) * 3, np.int32)
            mesh.loop_triangles.foreach_get("loops", loops)
            uv = np.empty(len(mesh.loops) * 2, np.float32)
            layer.data.foreach_get("uv", uv)
            tris.append(uv.reshape(-1, 2)[loops].reshape(-1, 3, 2))
        finally:
            evaluated.to_mesh_clear()
    return np.concatenate(tris) if tris else np.empty((0, 3, 2), np.float32)


def udim_tile(tris, number):
    """The triangles that sit in UDIM tile `number` (1001, 1002, ...), moved into 0-1."""
    if not len(tris):
        return tris
    u0, v0 = (number - 1001) % 10, (number - 1001) // 10
    centre = tris.mean(1)
    inside = (np.floor(centre[:, 0]) == u0) & (np.floor(centre[:, 1]) == v0)
    return tris[inside] - np.array([u0, v0], np.float32)


def grow(used, keep_edge):
    """Grow a mask by keep_edge px (4-neighbour steps)."""
    for _ in range(keep_edge):
        grown = used.copy()
        grown[1:] |= used[:-1]
        grown[:-1] |= used[1:]
        grown[:, 1:] |= used[:, :-1]
        grown[:, :-1] |= used[:, 1:]
        used = grown
    return used


def coverage(tris, width, height, keep_edge=1):
    """Texels (rows top-down) whose centre lies in a UV triangle, grown by keep_edge px so texels a bake filled
    just past a triangle's edge stay as baked. Triangles are tested in batches of similar size."""
    used = np.zeros((height, width), bool)
    if not len(tris):
        return grow(used, keep_edge)
    P = tris.astype(np.float64) * (width, height)
    P[..., 1] = height - P[..., 1]
    x0 = np.clip(np.floor(P[..., 0].min(1)).astype(np.int64), 0, width - 1)
    x1 = np.clip(np.ceil(P[..., 0].max(1)).astype(np.int64), 0, width - 1)
    y0 = np.clip(np.floor(P[..., 1].min(1)).astype(np.int64), 0, height - 1)
    y1 = np.clip(np.ceil(P[..., 1].max(1)).astype(np.int64), 0, height - 1)
    A, B, C = P[:, 0], P[:, 1], P[:, 2]
    den = (B[:, 1] - C[:, 1]) * (A[:, 0] - C[:, 0]) + (C[:, 0] - B[:, 0]) * (A[:, 1] - C[:, 1])
    eps = -1e-4
    keep = np.abs(den) > 1e-12
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    # Batch triangles whose boxes have the same size, so each batch is one broadcast over a (n, h, w) grid
    flat = used.reshape(-1)
    ids_all = np.nonzero(keep)[0]
    size_key = bh[ids_all] * (width + 1) + bw[ids_all]
    order = np.argsort(size_key, kind='stable')
    ids_all, size_key = ids_all[order], size_key[order]
    starts = np.flatnonzero(np.r_[True, size_key[1:] != size_key[:-1]])
    ends = np.r_[starts[1:], len(ids_all)]
    for b0, b1 in zip(starts.tolist(), ends.tolist()):
        ids = ids_all[b0:b1]
        bucket_w, bucket_h = int(bw[ids[0]]), int(bh[ids[0]])
        chunk = max(1, (1 << 22) // (bucket_w * bucket_h))
        ox = np.arange(bucket_w)
        oy = np.arange(bucket_h)
        for start in range(0, len(ids), chunk):
            i = ids[start:start + chunk]
            xs = x0[i, None] + ox                                # (n, sw) texel columns
            ys = y0[i, None] + oy                                # (n, sh) texel rows
            px = (xs + 0.5)[:, None, :]
            py = (ys + 0.5)[:, :, None]
            ax, ay = A[i, 0, None, None], A[i, 1, None, None]
            bx, by = B[i, 0, None, None], B[i, 1, None, None]
            cx, cy = C[i, 0, None, None], C[i, 1, None, None]
            d = den[i, None, None]
            w1 = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / d
            w2 = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / d
            inside = (w1 >= eps) & (w2 >= eps) & (w1 + w2 <= 1 - eps)
            n, r, c = np.nonzero(inside)
            flat[ys[n, r] * width + xs[n, c]] = True
    return grow(used, keep_edge)


def _workers():
    return max(1, min(8, os.cpu_count() or 1))


_SHIFTS = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))


def _flood_rows(seed, dist, s, r0, r1, scale, offset):
    """Jump flooding step `s` for rows r0..r1, in place: each texel keeps the nearest seed seen at any of its 8
    neighbours `s` away. Seeds are packed as row << 16 | column (-1 = none), so a neighbour strip being updated
    by another thread at the same time only ever shows an old or a new seed, both real ones. Distances are to
    texel centres row * scale + offset (scale > 1 on the coarse grid)."""
    h, w = seed.shape
    rows = r1 - r0
    d = np.empty((rows, w), np.int32)
    t = np.empty((rows, w), np.int32)
    b = np.empty((rows, w), bool)
    centre_y = np.arange(h, dtype=np.int32)[:, None] * scale + offset
    centre_x = np.arange(w, dtype=np.int32)[None, :] * scale + offset
    for ky, kx in _SHIFTS:
        dy, dx = ky * s, kx * s
        ty0, ty1 = max(r0, -dy), min(r1, h - max(0, dy))
        tx0, tx1 = max(0, -dx), w - max(0, dx)
        if ty1 <= ty0 or tx1 <= tx0:
            continue
        sy, sx = slice(ty0, ty1), slice(tx0, tx1)
        c = seed[ty0 + dy:ty1 + dy, tx0 + dx:tx1 + dx].copy()
        n = ty1 - ty0
        dd, tt, bb = d[:n, sx], t[:n, sx], b[:n, sx]
        np.right_shift(c, 16, out=dd)
        np.subtract(centre_y[sy], dd, out=dd)
        np.multiply(dd, dd, out=dd)
        np.bitwise_and(c, 0xFFFF, out=tt)
        np.subtract(centre_x[:, sx], tt, out=tt)
        np.multiply(tt, tt, out=tt)
        np.add(dd, tt, out=dd)
        np.less(c, 0, out=bb)
        dd[bb] = _BIG
        np.less(dd, dist[sy, sx], out=bb)
        np.copyto(dist[sy, sx], dd, where=bb)
        np.copyto(seed[sy, sx], c, where=bb)


def _flood(seed, dist, steps, pool=None, scale=1, offset=0):
    """Jump flooding over all steps, in row strips on the thread pool when there is one."""
    h = seed.shape[0]
    count = _workers() if pool is not None and h >= 256 else 1
    bounds = np.linspace(0, h, count + 1).astype(int).tolist()
    for s in steps:
        if count == 1:
            _flood_rows(seed, dist, s, 0, h, scale, offset)
        else:
            list(pool.map(lambda k: _flood_rows(seed, dist, s, bounds[k], bounds[k + 1], scale, offset),
                          range(count)))


def _halving(start):
    steps = []
    while start >= 1:
        steps.append(start)
        start //= 2
    return steps


def _pack(y, x):
    return np.where(y >= 0, (y.astype(np.int32) << 16) | x.astype(np.int32), -1).astype(np.int32)


def nearest_packed(used):
    """For every texel, the nearest used texel packed as row << 16 | column (-1 everywhere when none is used)."""
    H, W = used.shape
    if not used.any():
        return np.full((H, W), -1, np.int32)
    Hc, Wc = -(-H // _COARSE), -(-W // _COARSE)
    pad = np.zeros((Hc * _COARSE, Wc * _COARSE), bool)
    pad[:H, :W] = used
    blocks = pad.reshape(Hc, _COARSE, Wc, _COARSE).transpose(0, 2, 1, 3).reshape(Hc, Wc, _COARSE * _COARSE)
    first = blocks.argmax(2)
    seeded = blocks.any(2)
    cny = np.where(seeded, np.arange(Hc)[:, None] * _COARSE + first // _COARSE, -1)
    cnx = np.where(seeded, np.arange(Wc)[None, :] * _COARSE + first % _COARSE, -1)
    ccy = np.arange(Hc)[:, None] * _COARSE + _COARSE // 2
    ccx = np.arange(Wc)[None, :] * _COARSE + _COARSE // 2
    cdist = np.where(seeded, (ccy - cny) ** 2 + (ccx - cnx) ** 2, _BIG).astype(np.int32)
    coarse = _pack(cny, cnx)
    with ThreadPoolExecutor(_workers()) as pool:
        _flood(coarse, cdist, _halving(1 << (max(Hc, Wc) - 1).bit_length() - 1) + [1], pool,
               scale=_COARSE, offset=_COARSE // 2)
        seed = np.repeat(np.repeat(coarse, _COARSE, 0), _COARSE, 1)[:H, :W]
        yy, xx = np.indices((H, W), dtype=np.int32)
        seed = np.where(used, (yy << 16) | xx, seed).astype(np.int32)
        sy, sx = seed >> 16, seed & 0xFFFF
        dist = np.where(seed >= 0, (yy - sy) ** 2 + (xx - sx) ** 2, _BIG).astype(np.int32)
        del yy, xx, sy, sx
        _flood(seed, dist, _halving(_COARSE) + [2, 1], pool)
    return seed


def nearest_used(used):
    """For every texel, the row and column of the nearest used texel (-1 everywhere when nothing is used)."""
    seed = nearest_packed(used)
    none = seed < 0
    ny, nx = seed >> 16, seed & 0xFFFF
    ny[none] = -1
    nx[none] = -1
    return ny, nx


def _digest(tris):
    return hashlib.blake2b(np.ascontiguousarray(tris, np.float32).tobytes(), digest_size=16).digest()


def _cpu_map(tris, width, height, keep_edge):
    used = coverage(tris, width, height, keep_edge)
    if not used.any() or used.all():
        return None
    seed = nearest_packed(used)
    return IndexMap(((seed >> 16) * width + (seed & 0xFFFF)).reshape(-1), used.reshape(-1))


def _gpu_map(tris, width, height, keep_edge):
    global _gpu_failed
    if _gpu_failed:
        return False
    try:
        import bpy
        if bpy.app.background:
            return False
        from . import texture_dilate_gpu
        index = texture_dilate_gpu.nearest_index(tris, width, height, keep_edge)
    except Exception as error:
        _gpu_failed = True
        print(f"[RexTools3] GPU dilation unavailable, using the CPU from now on: {error}")
        return False
    if index is False:
        return False
    if index is None:
        return None
    used = index == np.arange(index.size, dtype=np.int32)
    if used.all():
        return None
    return IndexMap(index, used)


def index_map(tris, width, height, keep_edge=1, use_gpu=True):
    """The cached IndexMap for these UV triangles at this image size, or None when no texel needs filling
    (nothing covered, or everything). Call from the main thread: the GPU path needs Blender's GPU context."""
    key = (_digest(tris), width, height, keep_edge)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    result = _gpu_map(tris, width, height, keep_edge) if use_gpu else False
    if result is False:
        result = _cpu_map(tris, width, height, keep_edge)
    _cache[key] = result
    while len(_cache) > 1 and sum(m.nbytes for m in _cache.values() if m is not None) > _CACHE_BYTES:
        _cache.popitem(last=False)
    return result


def clear_cache():
    _cache.clear()


def dilate_pixels(pixels, imap):
    """A padded copy of pixels (H, W, C) from an IndexMap. Covered texels keep their exact values."""
    H, W, C = pixels.shape
    flat = np.ascontiguousarray(pixels).reshape(H * W, C)
    # One gather of whole texels: view each texel's channels as a single opaque item
    texel = np.dtype((np.void, C * flat.dtype.itemsize))
    result = np.take(flat.view(texel).reshape(-1), imap.index).view(flat.dtype).reshape(H * W, C)
    if C == 4:
        result[~imap.used, 3] = np.iinfo(flat.dtype).max if flat.dtype.kind == 'u' else 1.0
    return result.reshape(H, W, C)


def read_image(path):
    """(pixels (H, W, C), spec, pixel_type) of an image file, or None when it can't be read."""
    import OpenImageIO as oiio

    # ImageInput (not ImageBuf) so the file is closed again before it's overwritten
    src = oiio.ImageInput.open(path)
    if not src:
        return None
    try:
        spec = src.spec()
        H, W, C = spec.height, spec.width, spec.nchannels
        pixel_type = oiio.UINT8 if spec.format.basetype == oiio.UINT8 else (
            oiio.UINT16 if spec.format.basetype == oiio.UINT16 else oiio.FLOAT)
        pixels = src.read_image(0, 0, 0, C, pixel_type) if H and W else None
    finally:
        src.close()
    if pixels is None:
        return None
    return pixels.reshape(H, W, C), spec, pixel_type


def image_size(path):
    """(width, height) from the file's header, or None."""
    import OpenImageIO as oiio

    src = oiio.ImageInput.open(path)
    if not src:
        return None
    try:
        spec = src.spec()
        return spec.width, spec.height
    finally:
        src.close()


def write_image(path, pixels, spec, pixel_type, quality=None):
    """Write pixels (H, W, C) to path, keeping the colour space and compression of the source spec."""
    import OpenImageIO as oiio

    H, W, C = pixels.shape
    if (os.path.splitext(path)[1].lower() == ".png"
            and pixel_type == oiio.UINT8
            and pixels.dtype == np.uint8
            and C in (1, 3)
            and spec.getattribute("oiio:Gamma") is None):
        cs = str(spec.getattribute("oiio:ColorSpace") or "").lower()
        if not cs or "srgb" in cs or cs in ("linear", "lin_rec709", "lin_srgb", "data", "raw", "none"):
            from . import fast_png
            fast_png.write_png_u8(path, pixels, srgb_chunk=("srgb" in cs))
            return

    out = oiio.ImageBuf(oiio.ImageSpec(W, H, C, pixel_type))
    out.set_pixels(oiio.ROI(), np.ascontiguousarray(pixels))
    for key in ("oiio:ColorSpace", "oiio:Gamma", "compression"):
        value = spec.getattribute(key)
        if value is not None:
            out.specmod().attribute(key, value)
    out.specmod().attribute("png:compressionLevel", 3)
    if quality is not None:
        out.specmod().attribute("CompressionQuality", quality)
    if not out.write(path):
        raise IOError(out.geterror())


def dilate_file(path, tris, keep_edge=1):
    """Pad the image file at `path` in place from the UV triangles. Returns the share of texels filled (0-1),
    or None when the file can't be read or nothing is covered."""
    size = image_size(path)
    if not size or not size[0] or not size[1]:
        return None
    imap = index_map(tris, size[0], size[1], keep_edge)
    if imap is None:
        return None
    image = read_image(path)
    if image is None:
        return None
    pixels, spec, pixel_type = image
    write_image(path, dilate_pixels(pixels, imap), spec, pixel_type)
    return imap.filled
