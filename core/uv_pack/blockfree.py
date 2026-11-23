"""Free-block maps: F[j][y, x] is True when the 2^j x 2^j block with top-left cell (y, x) is entirely free.
A mask that contains a solid k x k block can only sit where that block lands on a free block, which one
boolean slice per block tests for every position at once. numpy only."""
import numpy as np

LEVELS = 5                      # block sizes 1, 2, 4, 8, 16
MARGIN = 1 << (LEVELS - 1)      # padding (treated as occupied) so shifted slices never leave the array


def _step(out, prev, h, y0, y1, x0, x1):
    out[y0:y1, x0:x1] = (prev[y0:y1, x0:x1] & prev[y0:y1, x0 + h:x1 + h]
                         & prev[y0 + h:y1 + h, x0:x1] & prev[y0 + h:y1 + h, x0 + h:x1 + h])


def build(occ: np.ndarray):
    """All levels for an occupancy array (True = occupied)."""
    H, W = occ.shape
    f0 = np.zeros((H + MARGIN, W + MARGIN), bool)
    f0[:H, :W] = ~occ
    maps = [f0]
    for j in range(1, LEVELS):
        f = np.zeros_like(f0)
        _step(f, maps[-1], 1 << (j - 1), 0, H, 0, W)
        maps.append(f)
    return maps


def empty(occ: np.ndarray):
    """build() for an atlas holding only the border ring."""
    H, W = occ.shape
    maps = []
    for j in range(LEVELS):
        k = 1 << j
        f = np.zeros((H + MARGIN, W + MARGIN), bool)
        f[1:max(1, H - k), 1:max(1, W - k)] = True
        maps.append(f)
    return maps


def update(maps, occ: np.ndarray, r0: int, r1: int, c0: int, c1: int):
    """Refresh the maps after occ[r0:r1, c0:c1] changed."""
    maps[0][r0:r1, c0:c1] = ~occ[r0:r1, c0:c1]
    for j in range(1, LEVELS):
        k = 1 << j
        _step(maps[j], maps[j - 1], k >> 1, max(0, r0 - k + 1), r1, max(0, c0 - k + 1), c1)


def mask_blocks(mask: np.ndarray, count: int = 3):
    """Up to `count` solid blocks of the mask for the filter: [(level, dy, dx)], the biggest size first,
    spread apart (first nearest the centroid, then farthest from those chosen)."""
    maps = build(~mask)
    mh, mw = mask.shape
    for j in range(LEVELS - 1, -1, -1):
        ys, xs = np.nonzero(maps[j][:mh, :mw])
        if len(ys):
            break
    else:
        return []
    cy, cx = np.nonzero(mask)
    cy, cx = cy.mean(), cx.mean()
    k = 1 << j
    d = (ys + k / 2.0 - cy) ** 2 + (xs + k / 2.0 - cx) ** 2
    pick = [int(d.argmin())]
    far = np.full(len(ys), np.inf)
    for _ in range(count - 1):
        a = pick[-1]
        far = np.minimum(far, (ys - ys[a]) ** 2 + (xs - xs[a]) ** 2)
        b = int(far.argmax())
        if far[b] <= 0:
            break
        pick.append(b)
    return [(j, int(ys[i]), int(xs[i])) for i in pick]
