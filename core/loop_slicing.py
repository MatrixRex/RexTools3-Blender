"""Cross-section outlines for Loop Retopo.

A slice through the high poly gives a soup of segments (one per triangle the plane
cuts). They are chained into loops by the mesh edge each point sits on, which is exact;
chains left open by holes in the shell are joined end to end when the gap is small.

The outline is then cleaned of cracks and chips by rasterizing it, closing the image
(dilate, then erode) and tracing the outline back out with marching squares. Anything
narrower than the fill width disappears, so the rings are built from the shape, not
from its surface damage.
"""
import numpy as np


def _area(pts):
    x, y = pts[:, 0], pts[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _chain(segments):
    """Closed loops and open chains from (start_key, end_key, start_pt, end_pt) segments."""
    nxt, pts = {}, {}
    for s, e, qa, qb in segments:
        nxt[s] = e
        pts[s] = qa
        pts.setdefault(e, qb)
    has_in = set(nxt.values())
    closed, open_ = [], []
    seen = set()
    # Open chains first, from keys nothing leads into
    for s0 in list(nxt):
        if s0 in seen or s0 in has_in:
            continue
        chain, cur = [], s0
        while cur in nxt and cur not in seen:
            seen.add(cur)
            chain.append(pts[cur])
            cur = nxt[cur]
        chain.append(pts[cur])
        open_.append(np.array(chain))
    for s0 in list(nxt):
        if s0 in seen:
            continue
        loop, cur = [], s0
        while cur in nxt and cur not in seen:
            seen.add(cur)
            loop.append(pts[cur])
            cur = nxt[cur]
        if cur == s0 and len(loop) >= 3:
            closed.append(np.array(loop))
    return closed, open_


def _join_open(chains, gap):
    """Join open chains end to start while their ends are within gap; close what closes."""
    chains = [c for c in chains if len(c) >= 2]
    loops = []
    while chains:
        cur = chains.pop()
        while True:
            end = cur[-1]
            if np.linalg.norm(end - cur[0]) <= gap and len(cur) >= 3:
                loops.append(cur)
                cur = None
                break
            best, bi, rev = None, None, False
            for i, c in enumerate(chains):
                d0 = np.linalg.norm(end - c[0])
                d1 = np.linalg.norm(end - c[-1])
                if best is None or d0 < best:
                    best, bi, rev = d0, i, False
                if d1 < best:
                    best, bi, rev = d1, i, True
            if bi is None or best > gap:
                break
            c = chains.pop(bi)
            cur = np.vstack([cur, c[::-1] if rev else c])
        if cur is not None and len(cur) >= 3 and np.linalg.norm(cur[-1] - cur[0]) <= gap * 3:
            loops.append(cur)
    return loops


def slice_loops(p, tris, z, gap):
    """Closed outlines of the mesh cut at height z, each (k, 2), counter-clockwise."""
    v = p[tris]
    above = v[:, :, 2] > z
    cnt = above.sum(axis=1)
    sel = np.nonzero((cnt == 1) | (cnt == 2))[0]
    if len(sel) == 0:
        return []
    a = above[sel]
    lone = np.where((cnt[sel] == 1)[:, None], a, ~a)
    i0 = lone.argmax(axis=1)
    t = tris[sel]
    rows = np.arange(len(sel))
    v0, v1, v2 = t[rows, i0], t[rows, (i0 + 1) % 3], t[rows, (i0 + 2) % 3]

    def cross(va, vb):
        pa, pb = p[va], p[vb]
        s = (z - pa[:, 2]) / (pb[:, 2] - pa[:, 2])
        return pa[:, :2] + s[:, None] * (pb[:, :2] - pa[:, :2])

    n = len(p)
    q1, q2 = cross(v0, v1), cross(v0, v2)
    k1 = np.minimum(v0, v1) * n + np.maximum(v0, v1)
    k2 = np.minimum(v0, v2) * n + np.maximum(v0, v2)
    up = cnt[sel] == 1
    start = np.where(up, k1, k2)
    end = np.where(up, k2, k1)
    qs = np.where(up[:, None], q1, q2)
    qe = np.where(up[:, None], q2, q1)
    closed, open_ = _chain(zip(start.tolist(), end.tolist(), qs, qe))
    loops = closed + _join_open(open_, gap)
    out = []
    for arr in loops:
        if _area(arr) < 0:
            arr = arr[::-1]
        out.append(arr)
    return out


# --- raster cleanup ---------------------------------------------------------------------

class Raster:
    """Fixed grid over the cross-section, shared by all slices."""

    def __init__(self, lo, hi, cell, pad):
        self.cell = cell
        self.origin = lo - pad * cell
        self.shape = tuple(int(np.ceil((hi[k] - lo[k]) / cell)) + 2 * pad + 1 for k in (1, 0))  # rows, cols

    def to_px(self, pts):
        return (pts - self.origin) / self.cell

    def to_world(self, px):
        return self.origin + px * self.cell

    def fill(self, loops):
        """Even-odd scanline fill of the polygons into a boolean image."""
        rows, cols = self.shape
        img = np.zeros((rows, cols), dtype=bool)
        xs_by_row = [[] for _ in range(rows)]
        for loop in loops:
            q = self.to_px(loop)
            a, b = q, np.roll(q, -1, axis=0)
            for (x0, y0), (x1, y1) in zip(a, b):
                if y0 == y1:
                    continue
                if y0 > y1:
                    x0, y0, x1, y1 = x1, y1, x0, y0
                r0, r1 = int(np.ceil(y0)), int(np.ceil(y1))  # rows with y0 <= r < y1
                for r in range(max(r0, 0), min(r1, rows)):
                    xs_by_row[r].append(x0 + (r - y0) / (y1 - y0) * (x1 - x0))
        for r, xs in enumerate(xs_by_row):
            if len(xs) < 2:
                continue
            xs.sort()
            for x0, x1 in zip(xs[0::2], xs[1::2]):
                c0, c1 = int(np.ceil(x0)), int(np.floor(x1))
                if c1 >= c0:
                    img[r, max(c0, 0):min(c1, cols - 1) + 1] = True
        return img

    @staticmethod
    def _grow(img, r, value):
        """Dilate (value True) or erode (value False) by r cells, 8-connected."""
        out = img.copy()
        for _ in range(r):
            g = out.copy()
            shifted = (out[:-1], out[1:], out[:, :-1], out[:, 1:])
            targets = (g[1:], g[:-1], g[:, 1:], g[:, :-1])
            for tgt, src in zip(targets, shifted):
                if value:
                    tgt |= src
                else:
                    tgt &= src
            if not value:
                g[0, :] = g[-1, :] = g[:, 0] = g[:, -1] = False
            out = g
        return out

    def close(self, img, r):
        if r <= 0:
            return img
        return self._grow(self._grow(img, r, True), r, False)

    # Marching squares, corner bits a(0,0) b(1,0) c(1,1) d(0,1); edges B R T L
    _CASES = {1: [('L', 'B')], 2: [('B', 'R')], 3: [('L', 'R')], 4: [('R', 'T')],
              5: [('B', 'R'), ('T', 'L')], 6: [('B', 'T')], 7: [('L', 'T')], 8: [('T', 'L')],
              9: [('B', 'T')], 10: [('L', 'B'), ('R', 'T')], 11: [('R', 'T')], 12: [('L', 'R')],
              13: [('B', 'R')], 14: [('L', 'B')]}

    def trace(self, img):
        """Closed outlines of the image regions, in world units, counter-clockwise."""
        m = img.astype(np.int8)
        idx = m[:-1, :-1] | (m[:-1, 1:] << 1) | (m[1:, 1:] << 2) | (m[1:, :-1] << 3)
        ys, xs = np.nonzero((idx != 0) & (idx != 15))
        adj = {}

        def key(edge, x, y):
            if edge == 'B':
                return ('h', x, y)
            if edge == 'T':
                return ('h', x, y + 1)
            if edge == 'L':
                return ('v', x, y)
            return ('v', x + 1, y)

        for y, x in zip(ys.tolist(), xs.tolist()):
            for e0, e1 in self._CASES[int(idx[y, x])]:
                k0, k1 = key(e0, x, y), key(e1, x, y)
                adj.setdefault(k0, []).append(k1)
                adj.setdefault(k1, []).append(k0)
        loops = []
        seen = set()
        for k0 in adj:
            if k0 in seen:
                continue
            loop, prev, cur = [], None, k0
            while cur not in seen:
                seen.add(cur)
                loop.append(cur)
                nb = [k for k in adj[cur] if k != prev]
                if not nb:
                    break
                prev, cur = cur, nb[0]
            if len(loop) >= 3 and cur == k0:
                px = np.array([(x + 0.5, y) if kind == 'h' else (x, y + 0.5) for kind, x, y in loop])
                w = self.to_world(px)
                if _area(w) < 0:
                    w = w[::-1]
                loops.append(w)
        return loops


def clean_outline(loops, raster, fill_px):
    """Largest outline after filling cracks narrower than fill_px cells, or None."""
    if not loops:
        return None
    img = raster.fill(loops)
    if not img.any():
        return None
    img = raster.close(img, fill_px)
    traced = raster.trace(img)
    if not traced:
        return None
    return max(traced, key=lambda l: abs(_area(l)))
