"""Occupancy grid and bottom-left position search. Rectangles are tested with a summed-area table, every
other shape exactly with bit windows (bitwin.py) after thinning by free-block maps (blockfree.py), so
islands can nest into each other's concave sides."""
from typing import Optional, Tuple

import numpy as np

from . import bitwin, blockfree
from .raster import Footprint

BL_CHUNK = 256
SMALL_WINDOW = 2500          # positions: below this the free-block thinning costs more than it saves


class Occupancy:
    """Atlas of `grid` columns and `rows` rows (default square). The border ring is stored as occupied."""

    def __init__(self, grid: int, rows: Optional[int] = None):
        self.g = grid
        self.rows = grid if rows is None else rows
        self.occ = np.zeros((self.rows + 2, grid + 2), bool)
        self.occ[0, :] = self.occ[-1, :] = True
        self.occ[:, 0] = self.occ[:, -1] = True
        self.top = 0                 # rows used so far
        self._S = None               # summed-area table (rectangles)
        self._win = None             # bit windows
        self._maps = None            # free-block maps
        self._empty = True

    # -- lazily built search structures -----------------------------------
    @property
    def win(self) -> np.ndarray:
        if self._win is None:
            self._win = bitwin.empty_windows(self.occ) if self._empty else bitwin.build_windows(self.occ)
        return self._win

    @property
    def maps(self):
        if self._maps is None:
            self._maps = blockfree.empty(self.occ) if self._empty else blockfree.build(self.occ)
        return self._maps

    def _sat(self, r0: int, r1: int):
        c = np.cumsum(self.occ[r0:r1], axis=0, dtype=np.int32)
        np.cumsum(c, axis=1, out=c)
        S = np.zeros((r1 - r0 + 1, self.g + 3), np.int32)
        S[1:, 1:] = c
        return S

    def _rect_free(self, mh: int, mw: int, ys: int, ye: int, xs: int, X: int) -> np.ndarray:
        """Flat occ-array indices of the positions (rows ys..ye-1, cols xs..X) where an mh x mw rectangle is free."""
        if self._S is None or self._S.shape[0] < ye + mh + 2:
            self._S = self._sat(0, min(self.rows + 2, max(ye + mh + 2, self.top + 2 * mh)))
        S = self._S
        free = (S[1 + mh + ys:1 + mh + ye, 1 + mw + xs:2 + mw + X] - S[1 + ys:1 + ye, 1 + mw + xs:2 + mw + X]
                - S[1 + mh + ys:1 + mh + ye, 1 + xs:2 + X] + S[1 + ys:1 + ye, 1 + xs:2 + X]) == 0
        return self._to_flat(np.flatnonzero(free), ys, xs, X)

    def _to_flat(self, idx, ys: int, xs: int, X: int):
        n = X - xs + 1
        return (idx // n + ys + 1) * (self.g + 2) + (idx % n + xs + 1)

    # -- search -----------------------------------------------------------
    def find(self, fp: Footprint, y_from: int = 0, y_to: Optional[int] = None, x_from: int = 0,
             x_to: Optional[int] = None, bound: Optional[int] = None) -> Optional[Tuple[tuple, int, int]]:
        """Bottom-left position for a footprint: (key, px, py) with key = (py + height, px, py); the lowest
        key wins. None if nothing fits. `y_from`/`y_to` and `x_from`/`x_to` restrict the scanned positions to
        rows [y_from, y_to) and columns [x_from, x_to]; `bound` ignores positions whose py + height > bound."""
        G, mh, mw = self.g, fp.mh, fp.mw
        if mh > self.rows or mw > G:
            return None
        X = G - mw if x_to is None else min(G - mw, x_to)
        xs = max(0, x_from)
        Y = min(self.rows - mh, self.top)
        if bound is not None:
            Y = min(Y, bound - mh)
        y0 = max(0, min(y_from, Y))
        y1 = Y + 1 if y_to is None else min(Y + 1, y_to)
        if y1 <= y0 or xs > X:
            return None
        W = G + 2
        for ys in range(y0, y1, BL_CHUNK):
            ye = min(ys + BL_CHUNK, y1)
            if fp.mask is None:
                b = self._rect_free(mh, mw, ys, ye, xs, X)
                b = int(b[0]) if b.size else -1
            else:
                small = (ye - ys) * (X - xs + 1) <= SMALL_WINDOW
                b = bitwin.first_valid(self.win, fp.tests(), ys, ye, xs, X, None if small else self.maps,
                                       None if small else fp.blocks())
            if b >= 0:
                y, x = b // W - 1, b % W - 1
                return (y + mh, x, y), x, y
        return None

    # -- mutation ---------------------------------------------------------
    def fits(self, px: int, py: int, fp: Footprint) -> bool:
        if px < 0 or py < 0 or px + fp.mw > self.g or py + fp.mh > self.rows:
            return False
        reg = self.occ[py + 1:py + 1 + fp.mh, px + 1:px + 1 + fp.mw]
        return not (reg.any() if fp.mask is None else (reg & fp.mask).any())

    def place(self, px: int, py: int, fp: Footprint):
        self._empty = False
        reg = self.occ[py + 1:py + 1 + fp.mh, px + 1:px + 1 + fp.mw]
        if fp.mask is None:
            reg[:] = True
        else:
            reg |= fp.mask
        if self._win is not None:
            m = fp.mask if fp.mask is not None else np.ones((fp.mh, fp.mw), bool)
            bitwin.add_mask(self._win, px + 1, py + 1, *(fp.tests() if fp.mask is not None else bitwin.pack_mask(m)))
        if self._maps is not None:
            blockfree.update(self._maps, self.occ, py + 1, py + 1 + fp.mh, px + 1, px + 1 + fp.mw)
        self.top = max(self.top, py + fp.mh)
        self._S = None
