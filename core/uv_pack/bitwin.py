"""Exact mask tests on bit windows. win[y, x] holds occ[y, x .. x+63] as the bits of one uint64, so a mask row
(up to 64 columns per chunk) is tested against every x at once with one AND. Any shape, holes and concave
rows included, is tested exactly; cost grows with mask height, not with shape complexity. numpy only."""
import sys

import numpy as np

B = 64
_U = np.uint64


def pack_mask(mask: np.ndarray):
    """(rows, chunks, values) of the non-empty 64-column chunks of a bool mask, densest first.
    Bit j of value = mask[row, 64 * chunk + j]."""
    mh, mw = mask.shape
    nch = (mw + B - 1) // B
    pad = np.zeros((mh, nch * B), bool)
    pad[:, :mw] = mask
    packed = np.packbits(pad, axis=1, bitorder='little')
    if sys.byteorder != 'little':
        packed = packed.reshape(mh, nch, 8)[:, :, ::-1]
    vals = np.ascontiguousarray(packed).view(_U).reshape(mh, nch)
    cnt = pad.reshape(mh, nch, B).sum(2)
    rr, kk = np.nonzero(vals)
    order = np.argsort(-cnt[rr, kk], kind='stable')
    rr, kk = rr[order], kk[order]
    return rr.astype(np.int64), kk.astype(np.int64), vals[rr, kk]


def empty_windows(occ: np.ndarray) -> np.ndarray:
    """build_windows for an atlas holding only the border ring, without a pass over the whole array."""
    H, n = occ.shape
    mid = np.zeros(n, _U)
    mid[0] |= _U(1)
    xs = np.arange(max(0, n - B), n)
    mid[xs] |= _U(1) << (n - 1 - xs).astype(_U)
    w = np.empty((H, n), _U)
    w[:] = mid
    w[0] = w[-1] = build_windows(np.ones((1, n), bool))[0]
    return w


def build_windows(occ: np.ndarray) -> np.ndarray:
    """win[y, x] bit b = occ[y, x + b] (zero beyond the right edge), by doubling."""
    w = occ.astype(_U)
    n = occ.shape[1]
    s = 1
    while s < B:
        if s < n:
            t = w.copy()
            t[:, :n - s] |= w[:, s:] << _U(s)
            w = t
        s *= 2
    return w


def add_mask(win: np.ndarray, px: int, py: int, rows, chunks, vals):
    """Or a placed mask (top-left occ cell py, px) into the windows."""
    n = win.shape[1]
    for k in np.unique(chunks).tolist():
        sel = chunks == k
        r = rows[sel]
        r0, r1 = int(r.min()), int(r.max())
        cb = px + B * k
        x0, x1 = max(0, cb - B + 1), min(n, cb + B)
        if x0 >= x1:
            continue
        v = np.zeros((r1 - r0 + 1, 1), _U)
        v[r - r0, 0] = vals[sel]
        d = cb - np.arange(x0, x1)
        left = np.left_shift(v, np.clip(d, 0, B - 1).astype(_U)[None, :])
        right = np.right_shift(v, np.clip(-d, 0, B - 1).astype(_U)[None, :])
        win[py + r0:py + r1 + 1, x0:x1] |= np.where(d[None, :] >= 0, left, right)


def first_valid(win: np.ndarray, tests, ys: int, ye: int, xs: int, X: int, maps, blocks) -> int:
    """Flat index (into win) of the occ cell of the first free position (row-major, so lowest row, then
    lowest column) with row in [ys, ye) and col in xs..X (atlas coordinates; occ cell = atlas + 1), or -1.
    `tests` = pack_mask output (densest rows first), `blocks` = blockfree.mask_blocks (None: no thinning).
    Positions are thinned by the free-block maps, then checked against every mask row in growing blocks of candidates."""
    rr, kk, vv = tests
    W = win.shape[1]
    n = X - xs + 1
    if blocks is None:                      # small window: every position is a candidate
        idx = np.arange((ye - ys) * n)
    else:
        ok = None
        for j, dy, dx in blocks:
            t = maps[j][ys + 1 + dy:ye + 1 + dy, 1 + dx + xs:2 + dx + X]
            ok = t if ok is None else (ok & t)
        idx = np.flatnonzero(ok)
        if idx.size == 0:
            return -1
    base = (idx // n + ys + 1) * W + (idx % n + xs + 1)
    flat = win.reshape(-1)
    offs = rr * W + B * kk
    nt, pos, step = len(rr), 0, 24
    while pos < base.size:
        cand = base[pos:pos + step]
        pos += step
        step *= 4
        i, g = 0, 4
        while i < nt and cand.size:
            sel = flat[cand[:, None] + offs[None, i:i + g]] & vv[None, i:i + g]
            cand = cand[(sel == 0).all(1)]
            i += g
            g *= 2
        if cand.size:
            return int(cand[0])
    return -1
