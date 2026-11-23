"""Packing passes (square atlas, strip, seeded), the scale search helpers and the plans of the heuristic search."""
import math
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from .islands import Prepared, free_angles
from .placement import Occupancy
from .raster import FootprintCache, TemplateBank, mask_footprint, rect_footprint, shape_footprint

TEMPLATE_GRID = 1024
SEED_ALL_ANGLES = False             # True: seeded islands may also pick another angle (`flex` allows it for rectangles)
SEED_SLACK = 2                              # rows (in coarse cells) a seeded island may drop below its seed
Placement = Tuple[float, int, int]          # (angle, px, py)


class PackTimeout(Exception):
    """Raised inside try_pack when the deadline passes; the caller keeps its best valid result."""


@dataclass
class Plan:
    order: List[int]
    angles: Dict[int, List[float]]


@dataclass
class Outcome:
    plan: Plan
    scale: float
    grid: int                                # grid the placements are expressed in
    placements: Dict[int, Placement]
    iterations: int
    budget_exceeded: bool = False


def build_fp(p: Prepared, a: float, scale: float, grid: int, half: int, cache: FootprintCache):
    key = (p.idx, int(round(a * 1e6)), scale, grid)
    fp = cache.get(key)
    if fp is None:
        r = p.rotated(a)
        c = scale * grid
        if p.is_rect:
            fp = rect_footprint(r.w * c, r.h * c, half)
        elif cache.bank is not None:
            fp = mask_footprint(cache.bank.mask(p, a, c), half)
        else:
            fp, _ = shape_footprint(r.tris * c, half)
        cache.put(key, fp)
    return fp


WINDOWS = (1, 4, 16, None)      # seed window half sizes in units of pad; None = the whole atlas


def _seeded_find(occ: Occupancy, fp, c: int, cx: int, pad: int, wide: int = 3):
    """Bottom-left search in a window around a seed (row c, column cx): +-pad cells, then wider ones
    (`wide` = how many widenings after the first window; the last is the whole atlas)."""
    for w in WINDOWS[:wide + 1]:
        w = None if w is None else w * pad
        if w is None:
            r = occ.find(fp)
        else:
            r = occ.find(fp, max(0, c - w), c + w + 1, max(0, cx - w), cx + w)
        if r is not None:
            return r
    return None


def _place_plan(preps, plan: Plan, scale, occ: Occupancy, grid, half, cache, deadline, seed, seed_ratio, slack,
                flex, abort_above=None, wide=3):
    out = {}
    pad = slack * int(math.ceil(seed_ratio))
    for idx in plan.order:
        if deadline is not None and time.perf_counter() > deadline:
            raise PackTimeout()
        p = preps[idx]
        sd = seed.get(idx) if seed else None
        if sd is not None:
            angs = plan.angles[idx] if (SEED_ALL_ANGLES or (flex and p.is_rect)) else [sd[0]]
        else:
            angs = plan.angles[idx]
        best = None
        for a in angs:
            fp = build_fp(p, a, scale, grid, half, cache)
            if sd is not None:
                r = _seeded_find(occ, fp, int(sd[2] * seed_ratio), int(sd[1] * seed_ratio), pad, wide)
            else:
                r = occ.find(fp, bound=(best[0][0][0] if best else None))
            if r is not None and (best is None or r[0] < best[0][0]):
                best = (r, a, fp)
        if best is None:
            return None
        (_, px, py), a, fp = best
        occ.place(px, py, fp)
        out[idx] = (a, px, py)
        if abort_above is not None and occ.top > abort_above:
            return None
    return out


def try_pack(preps, plan: Plan, scale: float, grid: int, half: int, cache: FootprintCache, deadline=None,
             seed: Optional[Dict[int, Placement]] = None, seed_ratio: float = 1.0, slack: int = SEED_SLACK,
             flex: bool = False, wide: int = 3):
    """Place every island in plan order into the square atlas. Returns {idx: (angle, px, py)} or None if
    one does not fit. Raises PackTimeout once `deadline` (perf_counter time) has passed.

    With `seed` (placements of an earlier packing of the same plan), each island is placed with only its
    seed angle, scanning bottom-left in a window around its seed (`seed_ratio` converts seed cells to this
    grid and scale), widening when nothing fits (`wide` steps: 1 = +-4 pad, 2 = +-16 pad, 3 = the whole atlas), so validity never loosens. With `flex`, rectangles (cheap to place) may also take any of their
    other angles."""
    return _place_plan(preps, plan, scale, Occupancy(grid), grid, half, cache, deadline, seed, seed_ratio,
                       slack, flex, None, wide)


def pack_strip(preps, plan: Plan, scale: float, grid: int, half: int, cache: FootprintCache, rows: int,
               deadline=None, abort_above: Optional[int] = None):
    """Place every island into an atlas `grid` wide and `rows` tall. Returns (placements, height) with
    height = rows used, or None when an island does not fit or, with `abort_above`, as soon as the height
    exceeds it (the plan can then no longer beat that height). The height is the score of a plan at this
    scale: a plan fits the square atlas when height <= grid."""
    occ = Occupancy(grid, rows)
    out = _place_plan(preps, plan, scale, occ, grid, half, cache, deadline, None, 1.0, SEED_SLACK, False,
                      abort_above)
    return None if out is None else (out, occ.top)


def bisect(preps, plan, grid, half, lo, hi, steps, cache, deadline=None, hard=False):
    """Largest fitting scale in [lo, hi]. With a deadline it stops early, keeping the best so far;
    `hard` also aborts a try in progress (otherwise a started try always completes)."""
    best = None
    for _ in range(steps):
        if deadline is not None and best is not None and time.perf_counter() > deadline:
            break
        mid = 0.5 * (lo + hi)
        try:
            pl = try_pack(preps, plan, mid, grid, half, cache, deadline if hard else None)
        except PackTimeout:
            break
        if pl is not None:
            best, lo = (mid, pl), mid
        else:
            hi = mid
    return best


def scale_upper_bound(preps, reps, grid, half) -> float:
    area = sum(preps[i].area for i in reps)
    s = 1.0 / math.sqrt(max(area, 1e-18))
    avail = max(1.0 - 2.0 * half / grid, 1.0 / grid)
    for i in reps:
        s = min(s, avail / max(preps[i].w, preps[i].h))
    return s


def make_plan(it: int, preps, reps, settings, rng) -> Plan:
    if it == 0:
        order = sorted(reps, key=lambda i: (-preps[i].area, i))
    else:
        mode = it % 3
        key = (lambda i: max(preps[i].w, preps[i].h)) if mode == 2 else (lambda i: preps[i].area)
        base = sorted(reps, key=lambda i: (-key(i), i))
        order, chunk = [], []
        for i in base:
            if chunk and (key(i) < 0.7 * key(chunk[0]) or len(chunk) >= 10):
                order.extend(int(j) for j in rng.permutation(chunk))
                chunk = []
            chunk.append(i)
        order.extend(int(j) for j in rng.permutation(chunk))
    angles = {}
    for i in reps:
        base = list(preps[i].angles)
        if it > 0 and not preps[i].is_rect and len(base) > 2 and settings.rotation == 'FREE':
            fa = free_angles()
            base = base + [fa[int(k)] for k in rng.integers(0, len(fa), 2) if fa[int(k)] not in base]
        angles[i] = base
    return Plan(order, angles)


def shrink_until_fit(preps, plan, grid, half, s, cache, factor=0.85, tries=40):
    for _ in range(tries):
        pl = try_pack(preps, plan, s, grid, half, cache)
        if pl is not None:
            return s, pl
        s *= factor
    raise RuntimeError("UV pack: islands cannot be placed at any scale")
