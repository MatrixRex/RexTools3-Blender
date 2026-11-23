"""Duplicate-shape detection (mirror invariant signature) and rigid matching of stacked islands."""
from dataclasses import replace
from collections import defaultdict
from typing import Dict, List, Tuple

import numpy as np

from .islands import HALF_PI, Prepared, tri_area
from .raster import rasterize

MATCH_RES = 32.0
MATCH_XOR = 0.08
MAX_F_DIFF = 0.05      # members may differ this much in density factor from their representative


class Signature:
    __slots__ = ("n", "area", "edges")

    def __init__(self, tris):
        t = np.asarray(tris, np.float64)
        self.n = len(t)
        self.area = tri_area(t)
        e = np.concatenate([np.linalg.norm(t[:, 1] - t[:, 0], axis=1),
                            np.linalg.norm(t[:, 2] - t[:, 1], axis=1),
                            np.linalg.norm(t[:, 0] - t[:, 2], axis=1)])
        self.edges = np.sort(e)

    def same(self, o: "Signature") -> bool:
        if self.n != o.n or abs(self.area - o.area) > 2e-3 * max(self.area, o.area) + 1e-12:
            return False
        scale = max(self.edges.max(), o.edges.max(), 1e-12)
        return bool(np.allclose(self.edges, o.edges, rtol=2e-3, atol=2e-4 * scale))


def with_density(mem: Prepared, f: float) -> Prepared:
    """A copy of `mem` scaled to density factor f (a stacked member is written with its representative's f)."""
    if f == mem.f:
        return mem
    r = f / mem.f
    return replace(mem, f=f, p0=mem.p0 * r, w=mem.w * r, h=mem.h * r, area=mem.area * r * r, _rot={})


def _match_xor(rep: Prepared, mem: Prepared, k: int) -> float:
    c = MATCH_RES / max(rep.w, rep.h, 1e-12)
    a = rasterize(rep.rotated(0.0).tris * c)
    b = rasterize(mem.rotated(k * HALF_PI).tris * c)
    H, W = max(a.shape[0], b.shape[0]), max(a.shape[1], b.shape[1])
    pa = np.zeros((H, W), bool)
    pb = np.zeros((H, W), bool)
    pa[:a.shape[0], :a.shape[1]] = a
    pb[:b.shape[0], :b.shape[1]] = b
    return float((pa ^ pb).sum()) / max(float(pa.sum()), 1.0)


def match_rotation(rep: Prepared, mem: Prepared, quarter_turns: bool = True):
    """Quarter-turn count k such that `mem` rotated by k*90 deg overlays `rep`, or None (e.g. mirrored).
    Without quarter turns only k = 0 is tried."""
    best, best_k = 1e9, None
    for k in range(4 if quarter_turns else 1):
        x = _match_xor(rep, mem, k)
        if x < best:
            best, best_k = x, k
    return best_k if best <= MATCH_XOR else None


def find_groups(preps: List[Prepared], settings=None) -> Tuple[List[int], Dict[int, Tuple[int, int]]]:
    """Returns (representatives, stack_of) with stack_of[member] = (representative, quarter turns)."""
    quarter = settings is None or settings.rotation != 'NONE'
    sigs = [Signature(p.island.tris) for p in preps]
    reps_by_n = defaultdict(list)
    reps, stack_of = [], {}
    for p in preps:
        placed = False
        for r in reps_by_n[sigs[p.idx].n]:
            if sigs[r].same(sigs[p.idx]) and abs(preps[r].f - p.f) <= MAX_F_DIFF * preps[r].f:
                k = match_rotation(preps[r], with_density(p, preps[r].f), quarter)
                if k is not None:
                    stack_of[p.idx] = (r, k)
                    placed = True
                    break
        if not placed:
            reps.append(p.idx)
            reps_by_n[sigs[p.idx].n].append(p.idx)
    return reps, stack_of
