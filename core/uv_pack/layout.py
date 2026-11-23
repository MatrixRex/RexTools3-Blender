"""Turn the search outcome into the full-resolution layout: placements, coverage and transforms."""
import math
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

import numpy as np

from .islands import HALF_PI, Prepared, island_transform
from .placement import Occupancy
from .raster import FootprintCache, rasterize
from .search import Outcome, build_fp
from .stacking import with_density


@dataclass
class Layout:
    valid: bool
    placements: Dict[int, Tuple[float, int, int]]    # island -> (angle, px, py) on the full grid
    counts: List[int]                                 # undilated cells per island
    fp_area: Dict[int, int]                           # dilated footprint cells per representative
    coverage: float
    packed_fraction: float                            # dilated union / atlas
    transforms: list = field(default_factory=list)


def build_layout(preps: List[Prepared], reps: List[int], stack_of: Dict[int, Tuple[int, int]],
                 outcome: Outcome, settings) -> Layout:
    G = settings.grid()
    half = settings.half_pad(G)
    ratio = G // outcome.grid
    s = outcome.scale
    cache = FootprintCache()
    occ = Occupancy(G)
    place, fp_area, valid = {}, {}, True
    for idx in sorted(reps):
        a, px, py = outcome.placements[idx]
        px, py = px * ratio, py * ratio
        fp = build_fp(preps[idx], a, s, G, half, cache)
        valid &= occ.fits(px, py, fp)
        occ.place(px, py, fp)
        place[idx] = (a, px, py)
        fp_area[idx] = int(fp.mask.sum()) if fp.mask is not None else fp.mh * fp.mw
    for j, (r, k) in stack_of.items():
        a, px, py = place[r]
        place[j] = (a + k * HALF_PI, px, py)

    canvas = np.zeros((G, G), bool)
    counts = [0] * len(preps)
    transforms = [None] * len(preps)
    for i, p in enumerate(preps):
        a, px, py = place[i]
        if i in stack_of:
            p = with_density(p, preps[stack_of[i][0]].f)     # same size as the representative it sits on
        u = rasterize(p.rotated(a).tris * (s * G))
        counts[i] = int(u.sum())
        x0, y0 = px + half, py + half
        h, w = min(u.shape[0], G - y0), min(u.shape[1], G - x0)
        if h > 0 and w > 0:
            canvas[y0:y0 + h, x0:x0 + w] |= u[:h, :w]
        transforms[i] = island_transform(p, a, s, (x0 / G, y0 / G))
    packed = float(occ.occ[1:G + 1, 1:G + 1].sum()) / (G * G)
    return Layout(valid, place, counts, fp_area, float(canvas.sum()) / (G * G), packed, transforms)
