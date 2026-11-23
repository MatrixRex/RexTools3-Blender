"""Conservative triangle rasterisation, square dilation, footprints and a footprint cache. numpy only."""
import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

EPS = 1e-6


def rasterize(tris) -> np.ndarray:
    """Boolean mask of every cell touched by the triangles. tris (T, 3, 2) in cell units, all >= 0.
    Row = y, column = x. Cells only touched on their boundary are not set."""
    t = np.asarray(tris, np.float64).reshape(-1, 3, 2)
    xs, ys = t[:, :, 0], t[:, :, 1]
    W = max(int(np.ceil(xs.max() - EPS)), 1)
    H = max(int(np.ceil(ys.max() - EPS)), 1)
    r0 = np.clip(np.floor(ys.min(1) + EPS).astype(np.int64), 0, H - 1)
    r1 = np.clip(np.ceil(ys.max(1) - EPS).astype(np.int64) - 1, 0, H - 1)
    r1 = np.maximum(r1, r0)
    cnt = r1 - r0 + 1
    total = int(cnt.sum())
    ti = np.repeat(np.arange(len(t)), cnt)
    start = np.cumsum(cnt) - cnt
    row = r0[ti] + (np.arange(total) - np.repeat(start, cnt))
    X, Y = xs[ti], ys[ti]                       # (P, 3)
    lo = row.astype(np.float64)[:, None]
    hi = lo + 1.0
    xmin = np.full(total, np.inf)
    xmax = np.full(total, -np.inf)
    inside = (Y >= lo - EPS) & (Y <= hi + EPS)
    xmin = np.minimum(xmin, np.where(inside, X, np.inf).min(1))
    xmax = np.maximum(xmax, np.where(inside, X, -np.inf).max(1))
    for a, b in ((0, 1), (1, 2), (2, 0)):
        ya, yb, xa, xb = Y[:, a], Y[:, b], X[:, a], X[:, b]
        d = yb - ya
        ok_d = np.abs(d) > 1e-12
        dd = np.where(ok_d, d, 1.0)
        for L in (lo[:, 0], hi[:, 0]):
            hit = ok_d & ((ya - L) * (yb - L) <= 0.0)
            xi = xa + (L - ya) * (xb - xa) / dd
            xmin = np.minimum(xmin, np.where(hit, xi, np.inf))
            xmax = np.maximum(xmax, np.where(hit, xi, -np.inf))
    good = np.isfinite(xmin)
    x0 = np.clip(np.floor(xmin[good] + EPS), 0, W - 1).astype(np.int64)
    x1 = np.clip(np.ceil(xmax[good] - EPS) - 1, 0, W - 1).astype(np.int64)
    x1 = np.maximum(x1, x0)
    rg = row[good]
    stride = W + 1
    n = H * stride
    diff = np.bincount(rg * stride + x0, minlength=n) - np.bincount(rg * stride + x1 + 1, minlength=n)
    return np.cumsum(diff.reshape(H, stride), axis=1)[:, :W] > 0


def _box_any(a: np.ndarray, h: int, axis: int) -> np.ndarray:
    """out[i] = any(a[i-h .. i+h]) along axis (bool), same length."""
    n = a.shape[axis]
    pad = [(0, 0), (0, 0)]
    pad[axis] = (h + 1, h)
    c = np.cumsum(np.pad(a.astype(np.int32), pad), axis=axis)
    sl_hi = [slice(None), slice(None)]
    sl_lo = [slice(None), slice(None)]
    sl_hi[axis] = slice(2 * h + 1, 2 * h + 1 + n)
    sl_lo[axis] = slice(0, n)
    return (c[tuple(sl_hi)] - c[tuple(sl_lo)]) > 0


def dilate(mask: np.ndarray, h: int) -> np.ndarray:
    """Square dilation by h cells; the result is larger by h on every side."""
    H, W = mask.shape
    if h <= 0:
        return mask.copy()
    if h <= 3:
        tmp = np.zeros((H, W + 2 * h), bool)
        for dx in range(2 * h + 1):
            tmp[:, dx:dx + W] |= mask
        out = np.zeros((H + 2 * h, W + 2 * h), bool)
        for dy in range(2 * h + 1):
            out[dy:dy + H] |= tmp
        return out
    p = np.zeros((H + 2 * h, W + 2 * h), bool)
    p[h:h + H, h:h + W] = mask
    return _box_any(_box_any(p, h, 1), h, 0)


# ---------------------------------------------------------------------------
# Footprints
# ---------------------------------------------------------------------------

@dataclass
class Footprint:
    mh: int
    mw: int
    mask: Optional[np.ndarray]                 # dilated mask, None = solid rectangle
    bands: Optional[list] = None               # unused (kept for compatibility)
    _tests: object = None
    _blocks: object = None

    def tests(self):
        """Bit-packed rows of the mask (see bitwin.pack_mask), built once."""
        if self._tests is None:
            from .bitwin import pack_mask
            self._tests = pack_mask(self.mask)
        return self._tests

    def blocks(self):
        """Solid blocks of the mask used to thin the candidate positions (see blockfree.mask_blocks)."""
        if self._blocks is None:
            from .blockfree import mask_blocks
            self._blocks = mask_blocks(self.mask)
        return self._blocks


def rect_footprint(w_cells: float, h_cells: float, half: int) -> Footprint:
    cw = max(int(np.ceil(w_cells - EPS)), 1) + 2 * half
    ch = max(int(np.ceil(h_cells - EPS)), 1) + 2 * half
    return Footprint(ch, cw, None)


def mask_footprint(u: np.ndarray, half: int) -> Footprint:
    d = dilate(u, half)
    return Footprint(d.shape[0], d.shape[1], d)


def shape_footprint(tris_cells, half: int) -> Tuple[Footprint, np.ndarray]:
    """Exact footprint of a triangle soup. Also returns the undilated mask."""
    u = rasterize(tris_cells)
    return mask_footprint(u, half), u


class TemplateBank:
    """Fine, scale independent rasters of each (island, rotation). A mask at any search scale is a
    conservative (outward rounded) block reduction of its template, which is much cheaper than
    rasterising triangles for every attempt."""

    def __init__(self, tpu: float):
        self.tpu = tpu            # template cells per normalised unit
        self.d = {}

    def _raster(self, p, a: float) -> np.ndarray:
        """Template raster of island p at rotation a. Quarter turns are the base raster turned in its own
        canvas: the geometry then sits up to one template cell off the true frame, which the outward
        rounding of `mask` (one extra template cell on each side) covers."""
        q = int(round(a / (math.pi / 2)))
        if abs(a - q * math.pi / 2) < 1e-9:
            base = self.d.get((p.idx, 'u'))
            if base is None:
                base = self.d[(p.idx, 'u')] = rasterize(p.rotated(0.0).tris * self.tpu)
            return (base, base.T[:, ::-1], base[::-1, ::-1], base.T[::-1])[q % 4]
        return rasterize(p.rotated(a).tris * self.tpu)

    def warm(self, preps, angles, c: float):
        """Build the templates of every island at its rotations (so later timings exclude them)."""
        for p in preps:
            if not p.is_rect:
                for a in angles[p.idx]:
                    self.mask(p, a, c)

    def mask(self, p, a: float, c: float) -> np.ndarray:
        """Cells touched by island p at rotation a when one normalised unit spans c cells."""
        key = (p.idx, int(round(a * 1e6)))
        t = self.d.get(key)
        if t is None:
            u = self._raster(p, a)
            sat = np.zeros((u.shape[0] + 1, u.shape[1] + 1), np.int32)
            sat[1:, 1:] = u.cumsum(0).cumsum(1)
            t = self.d[key] = sat
        r = p.rotated(a)
        H, W = t.shape[0] - 1, t.shape[1] - 1
        kk = self.tpu / c
        ch = max(int(np.ceil(r.h * c - EPS)), 1)
        cw = max(int(np.ceil(r.w * c - EPS)), 1)
        iy, ix = np.arange(ch), np.arange(cw)
        y0 = np.minimum(np.maximum(np.floor(iy * kk).astype(np.int64) - 1, 0), H)[:, None]
        y1 = np.minimum(np.ceil((iy + 1) * kk).astype(np.int64) + 1, H)[:, None]
        x0 = np.minimum(np.maximum(np.floor(ix * kk).astype(np.int64) - 1, 0), W)[None, :]
        x1 = np.minimum(np.ceil((ix + 1) * kk).astype(np.int64) + 1, W)[None, :]
        return (t[y1, x1] - t[y0, x1] - t[y1, x0] + t[y0, x0]) > 0


class FootprintCache:
    """Footprints keyed by (island, rotation, scale, grid)."""

    def __init__(self, limit: int = 6000, bank=None):
        self.d = {}
        self.limit = limit
        self.bank = bank

    def get(self, key):
        return self.d.get(key)

    def put(self, key, fp):
        if len(self.d) >= self.limit:
            self.d.clear()
        self.d[key] = fp
