"""Image helpers for view edits: resize, square padding, API mask, alignment, colour match, feathering.

Numpy only (no bpy). Images are float32 (H, W, 4) arrays in Blender's row order (row 0 = bottom),
values 0-1, straight alpha. Masks are float32 (H, W), 1 = edit.
The square padding, alignment and colour match follow Asset Studio (apps/server/src/align.ts, edit.ts).
"""
import numpy as np


# ---------------------------------------------------------------------------
# Resampling
# ---------------------------------------------------------------------------

def _box_reduce(img, f):
    """Average f x f blocks (crops the remainder)."""
    h, w = img.shape[0] // f * f, img.shape[1] // f * f
    a = img[:h, :w]
    shape = (h // f, f, w // f, f) + a.shape[2:]
    return a.reshape(shape).mean(axis=(1, 3))


def sample_bilinear(img, x, y):
    """Sample img at pixel coords x, y (arrays, pixel centres at +0.5). Edges clamp."""
    h, w = img.shape[:2]
    x = np.clip(np.asarray(x, np.float64) - 0.5, 0, w - 1.0001)
    y = np.clip(np.asarray(y, np.float64) - 0.5, 0, h - 1.0001)
    x0 = x.astype(np.int64)
    y0 = y.astype(np.int64)
    fx = x - x0
    fy = y - y0
    if img.ndim == 3:
        fx = fx[..., None]
        fy = fy[..., None]
    a = img[y0, x0]
    b = img[y0, x0 + 1]
    c = img[y0 + 1, x0]
    d = img[y0 + 1, x0 + 1]
    return (a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy


def resize(img, w, h):
    """Resize to w x h (stretching). Box-reduces first when shrinking a lot, so edges do not alias."""
    f = int(min(img.shape[1] / max(w, 1), img.shape[0] / max(h, 1)))
    if f >= 2:
        img = _box_reduce(img, f)
    sh, sw = img.shape[:2]
    xs = (np.arange(w) + 0.5) * (sw / w)
    ys = (np.arange(h) + 0.5) * (sh / h)
    gx, gy = np.meshgrid(xs, ys)
    return sample_bilinear(img, gx, gy).astype(np.float32)


def blur(a, radius):
    """Approximate gaussian blur (three box passes) of a 2D array."""
    r = max(1, int(radius))
    out = a.astype(np.float32)
    for _ in range(3):
        for axis in (0, 1):
            pad = [(0, 0), (0, 0)]
            pad[axis] = (r + 1, r)
            c = np.cumsum(np.pad(out, pad, mode="edge"), axis=axis, dtype=np.float64)
            n = out.shape[axis]
            if axis == 0:
                out = ((c[2 * r + 1:2 * r + 1 + n] - c[:n]) / (2 * r + 1)).astype(np.float32)
            else:
                out = ((c[:, 2 * r + 1:2 * r + 1 + n] - c[:, :n]) / (2 * r + 1)).astype(np.float32)
    return out


# ---------------------------------------------------------------------------
# Square padding (the router always answers with a roughly square image)
# ---------------------------------------------------------------------------

def to_square(img):
    """Centre img on a transparent square. Returns (square, side, box) with box = (left, bottom, w, h)."""
    h, w = img.shape[:2]
    side = max(w, h)
    left, bottom = (side - w) // 2, (side - h) // 2
    sq = np.zeros((side, side) + img.shape[2:], np.float32)
    sq[bottom:bottom + h, left:left + w] = img
    return sq, side, (left, bottom, w, h)


def from_square(result, side, box):
    """Cut the box back out of the model's answer, after stretching it to the square it was sent as."""
    left, bottom, w, h = box
    return resize(result, side, side)[bottom:bottom + h, left:left + w]


def api_mask(mask, side, box):
    """The API mask on the square canvas: opaque where the image stays, transparent where it may change."""
    left, bottom, w, h = box
    out = np.ones((side, side, 4), np.float32)
    out[bottom:bottom + h, left:left + w, 3] = 1.0 - np.clip(mask, 0, 1)
    return out


# ---------------------------------------------------------------------------
# Alignment: line the answer up with the original over the kept (unmasked) part
# ---------------------------------------------------------------------------

def _gray(img, w, h):
    small = resize(img, w, h)
    a = small[..., 3:4]
    rgb = small[..., :3] * a + 0.5 * (1 - a)  # flatten on mid grey
    return (rgb @ np.array([0.299, 0.587, 0.114], np.float32)) * 255.0


def _edges(g):
    e = np.zeros_like(g)
    e[1:-1, 1:-1] = np.abs(g[1:-1, 2:] - g[1:-1, :-2]) + np.abs(g[2:, 1:-1] - g[:-2, 1:-1])
    return e


def _kept_points(mask, w, h, want):
    m = blur(resize(mask, w, h), 2)
    m[:2, :] = 1
    m[-2:, :] = 1
    m[:, :2] = 1
    m[:, -2:] = 1
    ys, xs = np.nonzero(m < 20 / 255)
    step = max(1, len(xs) // want)
    return xs[::step], ys[::step]


def _costs(eb, ea, xs, ys, k, oxs, oys):
    """Mean edge difference for each candidate offset (oxs[i], oys[i]) at scale k."""
    h, w = ea.shape
    u = np.rint((xs[None, :] - oxs[:, None]) / k).astype(np.int64)
    v = np.rint((ys[None, :] - oys[:, None]) / k).astype(np.int64)
    inside = (u >= 0) & (v >= 0) & (u < w) & (v < h)
    a = np.where(inside, ea[np.clip(v, 0, h - 1), np.clip(u, 0, w - 1)], 255.0)
    return np.abs(a - eb[ys, xs][None, :]).mean(axis=1)


def _search(base, answer, mask, size, around=None):
    H, W = base.shape[:2]
    S = size / max(W, H)
    w, h = max(8, round(W * S)), max(8, round(H * S))
    eb, ea = _edges(_gray(base, w, h)), _edges(_gray(answer, w, h))
    xs, ys = _kept_points(mask, w, h, 14000 if around else 5000)
    if len(xs) < 200:
        return None
    identity = _costs(eb, ea, xs, ys, 1.0, np.zeros(1), np.zeros(1))[0]
    best = (identity, 1.0, 0.0, 0.0)
    if around:
        ks = np.arange(around[0] - 0.01, around[0] + 0.0101, 0.0025)
        d = np.arange(-2, 2.01, 0.5)
        dx, dy = [g.ravel() for g in np.meshgrid(d, d)]
        for k in ks:
            ox, oy = around[1] * S + dx, around[2] * S + dy
            c = _costs(eb, ea, xs, ys, k, ox, oy)
            i = int(c.argmin())
            if c[i] < best[0]:
                best = (c[i], k, ox[i], oy[i])
    else:
        r = round(max(w, h) * 0.06)
        d = np.arange(-r, r + 1, dtype=np.float64)
        dx, dy = [g.ravel() for g in np.meshgrid(d, d)]
        for k in np.arange(0.85, 1.1501, 0.01):
            ox, oy = (1 - k) * w / 2 + dx, (1 - k) * h / 2 + dy
            c = _costs(eb, ea, xs, ys, k, ox, oy)
            i = int(c.argmin())
            if c[i] < best[0]:
                best = (c[i], k, ox[i], oy[i])
    c, k, ox, oy = best
    return dict(k=float(k), ox=float(ox / S), oy=float(oy / S), gain=float(1 - c / max(1e-6, identity)))


def _warp(answer, k, ox, oy):
    """The answer scaled by k and placed at (ox, oy); edges repeat where it no longer covers."""
    H, W = answer.shape[:2]
    gx, gy = np.meshgrid(np.arange(W) + 0.5, np.arange(H) + 0.5)
    return sample_bilinear(answer, (gx - ox) / k, (gy - oy) / k).astype(np.float32)


def _match_colours(base, answer, mask):
    """Match the answer's colours to the base over the kept part (per channel mean and contrast)."""
    H, W = base.shape[:2]
    s = 256 / max(W, H)
    w, h = max(8, round(W * s)), max(8, round(H * s))
    b, a, m = resize(base, w, h), resize(answer, w, h), resize(mask, w, h)
    sel = (m < 20 / 255) & (b[..., 3] > 200 / 255)
    if sel.sum() < 100:
        return answer
    out = answer.copy()
    for c in range(3):
        bb, aa = b[..., c][sel], a[..., c][sel]
        g = float(np.clip(np.sqrt(bb.var() / max(aa.var(), 1e-8)), 0.8, 1.25))
        out[..., c] = np.clip(answer[..., c] * g + (bb.mean() - g * aa.mean()), 0, 1)
    return out


def align_answer(base, answer, mask, log=print):
    """The answer lined up with the base over the kept part, colours matched. Unchanged when moving it does not
    fit noticeably better."""
    out = answer
    H, W = base.shape[:2]
    try:
        coarse = _search(base, answer, mask, 256)
        if coarse and coarse["gain"] > 0.03 and (abs(coarse["k"] - 1) > 0.004 or
                                                 np.hypot(coarse["ox"], coarse["oy"]) > max(W, H) * 0.002):
            fine = _search(base, answer, mask, 640, (coarse["k"], coarse["ox"], coarse["oy"])) or coarse
            out = _warp(answer, fine["k"], fine["ox"], fine["oy"])
            log(f"[view edit] answer scaled {fine['k']:.3f}, moved {fine['ox']:.0f}, {fine['oy']:.0f} px")
        out = _match_colours(base, out, mask)
    except Exception as e:  # alignment is a refinement; never lose the answer over it
        log(f"[view edit] alignment skipped: {e}")
    return out


def feathered(mask, frac=0.012):
    """The painted mask, softened at its edge by a fraction of the image size."""
    return np.clip(blur(mask, max(2, round(max(mask.shape) * frac))), 0, 1)
