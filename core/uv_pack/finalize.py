"""Final stage: express the best arrangement on the full grid. The arrangement is carried over unchanged
when the full-grid footprints still do not overlap (they are never larger than the coarse ones), otherwise
it is re-placed seeded by the old positions, shrinking only if that fails too."""
import time

from .placement import Occupancy
from .search import PackTimeout, build_fp, try_pack

SHRINK_FACTORS = (0.97, 0.92, 0.85, 0.75, 0.65, 0.5)
MIN_REPLACE = 0.6           # seconds the full-grid re-placement may run past the deadline


def _keep(preps, plan, scale, grid, half, placements, from_grid, cache):
    """The previous grid's arrangement carried over unchanged (positions times the grid ratio), when the
    finer footprints still do not overlap. Guarantees the finer grid starts no worse than the coarser one."""
    if grid % from_grid:
        return None
    k = grid // from_grid
    occ = Occupancy(grid)
    out = {}
    for idx in plan.order:
        a, px, py = placements[idx]
        fp = build_fp(preps[idx], a, scale, grid, half, cache)
        if not occ.fits(px * k, py * k, fp):
            return None
        occ.place(px * k, py * k, fp)
        out[idx] = (a, px * k, py * k)
    return out


def place_full_grid(preps, reps, candidates, coarse_grid, settings, cache, deadline):
    """Express the best candidate (scale, placements, plan) made on `coarse_grid` on `settings.grid()`.
    Returns (plan, scale, placements) or None."""
    grid = settings.grid()
    half = settings.half_pad(grid)
    scale, coarse, plan = candidates[0]
    kept = _keep(preps, plan, scale, grid, half, coarse, coarse_grid, cache)
    if kept is not None:
        return plan, scale, kept
    # The carried arrangement overlaps at the finer resolution: re-place it seeded by the old positions (it
    # gets at least MIN_REPLACE seconds even when the budget is spent), shrinking if it still does not fit.
    for f in (1.0,) + SHRINK_FACTORS:
        s = scale * f
        dl = max(deadline, time.perf_counter() + MIN_REPLACE) if f == 1.0 else None
        try:
            pl = try_pack(preps, plan, s, grid, half, cache, dl, seed=coarse,
                          seed_ratio=(grid / float(coarse_grid)) * f, slack=2, flex=True)
        except PackTimeout:
            pl = None
        if pl is not None:
            return plan, s, pl
    return None
