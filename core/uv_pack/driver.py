"""Search driver: scale search and plan search on a coarse grid (strip packing), then the full-grid refinement."""
import math
import time
from typing import List

import numpy as np

from .finalize import place_full_grid
from .islands import Prepared
from .raster import FootprintCache, TemplateBank
from .search import (TEMPLATE_GRID, Outcome, PackTimeout, make_plan, pack_strip, scale_upper_bound,
                     shrink_until_fit)

START_SHARE = 0.76         # first guess of the scale as a share of the area bound
SCALE_ROUNDS = 5            # strip packs the scale search may spend
SPAN_CELLS = 8              # median island should span this many coarse cells
MIN_PAD_CELLS = 2           # padding should span this many coarse cells (resolves 2 px at 1k padding)
TRY_SECONDS = 1.0e-3        # coarse pack cost per island at grid 256 (cost model of choose_grid)
TRY_SHARE = 1.0 / 14        # one coarse pack may take this share of the budget
FINE_COST = {2: 1.7, 4: 6.0, 8: 24.0}   # cost of the first pack on a grid this many times finer, relative to the coarse one
FINE_SHARE = 0.5            # share of the time left the first fine pack may take
FINE_GAIN = 1.015           # scale gain assumed for the first fine pack (the fine grid rounds less)
FINE_RESERVE = 1.5          # fine packs worth of time kept for the fine stage
FINE_ROUNDS = 3             # strip packs the fine stage may spend
FINAL_TAIL = 0.0015         # seconds per island kept for carrying the result to the full grid
MIN_ITERS = 6               # plans the search tries even when the budget is short


def choose_grid(preps: List[Prepared], reps: List[int], settings) -> int:
    """Coarse grid from island size and padding: the median island spans SPAN_CELLS cells and the padding
    MIN_PAD_CELLS cells where the cost model allows; never above settings.search_grid or the full grid."""
    cap = settings.search_grid_size()
    area = sum(preps[i].area for i in reps)
    s_est = 0.75 / math.sqrt(max(area, 1e-18))
    med = float(np.median([max(preps[i].w, preps[i].h) for i in reps]))
    g = 64
    while g < cap and (med * s_est * g < SPAN_CELLS or settings.pad_cells(g) < MIN_PAD_CELLS and g < 256):
        g *= 2
    while g > 64 and len(reps) * TRY_SECONDS * (g / 256.0) ** 1.5 > TRY_SHARE * settings.time_budget:
        g //= 2
    return min(g, cap)


def find_scale(preps, reps, plan, gc, hc, cache, s_hi):
    """Largest scale (to a few percent) at which `plan` fits the coarse atlas, from strip packs: the used
    height scales with the square of the scale. Returns (scale, placements, height, seconds of the last pack)."""
    rows = int(gc * 1.5)
    s, best, dt = START_SHARE * s_hi, None, 0.0
    for _ in range(SCALE_ROUNDS):
        t = time.perf_counter()
        r = pack_strip(preps, plan, s, gc, hc, cache, rows)
        dt = time.perf_counter() - t
        if r is None:
            s *= 0.8
            continue
        pl, h = r
        if h <= gc and (best is None or s > best[0]):
            best = (s, pl, h)
        if best is not None and h >= 0.965 * gc and h <= gc:
            break
        s = min(s * math.sqrt(gc / h) * (0.995 if h <= gc else 0.985), s_hi)
    if best is None:
        s, pl = shrink_until_fit(preps, plan, gc, hc, s * 0.9, cache)
        best = (s, pl, gc)
    return best + (dt,)


def fine_stage(preps, reps, plan, scale, gf, settings, cache, deadline, est):
    """Pack `plan` on the finer grid `gf` (less rounding waste, so a larger scale fits). A second pack
    corrects the scale from the first one's height when time allows (`est` = seconds per pack).
    Returns (scale, placements) or None."""
    hf = settings.half_pad(gf)
    s_hi = scale_upper_bound(preps, reps, gf, hf)
    s, best = min(scale * FINE_GAIN, s_hi), None
    for k in range(FINE_ROUNDS):
        if k > 0 and time.perf_counter() + est > deadline:
            break
        r = pack_strip(preps, plan, s, gf, hf, cache, int(gf * 1.5))
        if r is None:
            s *= 0.97
            continue
        pl, h = r
        if h <= gf and (best is None or s > best[0]):
            best = (s, pl)
        if best is not None and h >= 0.995 * gf and h <= gf:
            break
        s = min(s * math.sqrt(gf / h) * 0.997, s_hi)
    return best


def choose_fine(gc: int, G: int, t_pack: float, remaining: float) -> int:
    """Finest grid (a power-of-two multiple of gc, at most G) whose estimated first pack takes at most
    FINE_SHARE of the time left; gc itself when none does."""
    best, r = gc, 2
    while gc * r <= G:
        if t_pack * FINE_COST.get(r, 24.0 * (r / 8.0) ** 2) <= FINE_SHARE * remaining:
            best = gc * r
        r *= 2
    return best


def run_search(preps: List[Prepared], reps: List[int], settings, t0: float) -> Outcome:
    rng = np.random.default_rng(settings.seed)
    G = settings.grid()
    gc = choose_grid(preps, reps, settings)
    hc = settings.half_pad(gc)
    deadline = t0 + settings.time_budget
    area = sum(preps[i].area for i in reps)
    cache = FootprintCache(bank=TemplateBank(TEMPLATE_GRID / math.sqrt(max(area, 1e-18))))
    s_hi = scale_upper_bound(preps, reps, gc, hc)

    plan0 = make_plan(0, preps, reps, settings, rng)
    cache.bank.warm(preps, plan0.angles, START_SHARE * s_hi * gc)
    scale, pl, h, t_pack = find_scale(preps, reps, plan0, gc, hc, cache, s_hi)
    plan = plan0
    iters, stall = 1, 0
    rows = int(gc * 1.5)
    now = time.perf_counter()
    gf = choose_fine(gc, G, t_pack, deadline - now - FINAL_TAIL * len(reps))
    est = t_pack * FINE_COST.get(gf // gc, 24.0 * (gf / gc / 8.0) ** 2) if gf > gc else 0.0
    tail = FINAL_TAIL * len(reps) * (G / 1024.0) ** 1.5 if G > gf else 0.0
    phase1_end = deadline - tail - FINE_RESERVE * est
    min_end = now + (MIN_ITERS - 1) * 0.5 * t_pack
    phase1_end = max(phase1_end, min(min_end, deadline - tail - est))
    # Plan search: every plan is packed at the same scale, so the used height is its score.
    while iters < settings.max_iters and stall < settings.stall and time.perf_counter() < phase1_end:
        cand = make_plan(iters, preps, reps, settings, rng)
        iters += 1
        try:
            r = pack_strip(preps, cand, scale, gc, hc, cache, rows, phase1_end, abort_above=h)
        except PackTimeout:
            break
        if r is not None and r[1] < h:
            pl, h, plan, stall = r[0], r[1], cand, 0
        else:
            stall += 1
    grid = gc
    if gf > gc:
        got = fine_stage(preps, reps, plan, scale, gf, settings, cache, deadline - tail, est)
        if got is not None:
            scale, pl = got
            grid = gf
    out = Outcome(plan, scale, grid, pl, iters, False)
    fine = place_full_grid(preps, reps, [(scale, pl, plan)], grid, settings, cache, deadline)
    if fine is not None:
        out = Outcome(fine[0], fine[1], G, fine[2], iters, False)
    out.budget_exceeded = time.perf_counter() > deadline + 0.05
    return out
