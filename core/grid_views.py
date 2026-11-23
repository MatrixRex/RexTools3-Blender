"""Grid view edits: cameras around a masked surface patch, and the 2x2 grid image they are sent in.

Numpy only. Images follow view_edit_image's convention ((H, W, 4) float32, row 0 = bottom).
"""
import numpy as np

from .view_edit_image import resize

GUTTER = 24  # grey space between tiles, so the model keeps them apart


def _sphere_dirs(n=200):
    i = np.arange(n) + 0.5
    phi = np.arccos(1 - 2 * i / n)
    theta = np.pi * (1 + 5 ** 0.5) * i
    return np.c_[np.cos(theta) * np.sin(phi), np.sin(theta) * np.sin(phi), np.cos(phi)]


def _splat_zbuf(view, points, res):
    """A small depth buffer from dense surface points (much faster than rasterising a big mesh)."""
    from .mesh_raster import project
    xy, d = project(view, points)
    ok = (xy[:, 0] >= 0) & (xy[:, 0] < res) & (xy[:, 1] >= 0) & (xy[:, 1] < res) & (d > 0)
    zbuf = np.full((res, res), np.inf)
    np.minimum.at(zbuf, (xy[ok, 1].astype(int), xy[ok, 0].astype(int)), d[ok])
    return zbuf


def choose_visible_views(mesh, P, N, centre, dist, fov, count=4, max_points=3000, candidates=64, res=128,
                         surface=None):
    """Directions (count, 3) whose cameras see the masked points best, occlusion included: every candidate
    direction around the patch is rendered as a small depth buffer, and points count only where they are the
    nearest surface and face the camera. Greedy coverage, with chosen views kept at least ~25 degrees apart.
    surface: optional dense points over the whole mesh; the depth buffers are splatted from them instead of
    rasterising the mesh 64 times.

    Returns (directions, share of the points at least one chosen view sees well, counting only points some
    candidate can see at all: faces buried inside the mesh are never shown, so they do not count)."""
    from .mesh_raster import look_at_view, project, rasterize
    if len(P) > max_points:
        idx = np.linspace(0, len(P) - 1, max_points).astype(int)
        P, N = P[idx], N[idx]
    n0 = N.mean(0)
    n0 = n0 / (np.linalg.norm(n0) + 1e-12)
    dirs = _sphere_dirs(candidates)
    dirs = dirs[dirs @ n0 > np.cos(np.radians(110))]  # nothing from straight behind the patch
    tol = max(0.005, dist * 0.01)
    score = np.zeros((len(P), len(dirs)), np.float32)
    for k, d in enumerate(dirs):
        v = look_at_view(centre, d, dist, fov, res)
        xy, dp = project(v, P)
        zbuf = _splat_zbuf(v, surface, res) if surface is not None else rasterize(v, mesh)[0]
        inside = (xy[:, 0] >= 0) & (xy[:, 0] < res) & (xy[:, 1] >= 0) & (xy[:, 1] < res) & (dp > 0)
        x = np.clip(xy[:, 0].astype(int), 0, res - 1)
        y = np.clip(xy[:, 1].astype(int), 0, res - 1)
        to_eye = v["eye"] - P
        to_eye /= np.linalg.norm(to_eye, axis=1, keepdims=True) + 1e-12
        facing = np.clip((N * to_eye).sum(1), 0, None)
        score[:, k] = (inside & (dp - zbuf[y, x] < tol)) * facing ** 2
    chosen = [int(score.sum(0).argmax())]
    cur = score[:, chosen[0]].copy()
    for _ in range(count - 1):
        gain = np.maximum(score, cur[:, None]).sum(0) - cur.sum()
        near = np.max(np.stack([dirs @ dirs[c] for c in chosen]), axis=0)
        gain = gain * np.clip((1.0 - near) / (1.0 - np.cos(np.radians(25))), 0.0, 1.0)
        k = int(gain.argmax())
        if gain[k] <= 1e-6:  # nothing more to see: spread the rest out for context
            k = int(np.argmin(near))
        chosen.append(k)
        cur = np.maximum(cur, score[:, k])
    seeable = (score > 0).any(1)
    coverage = float((cur[seeable] > 0.07).mean()) if seeable.any() else 0.0  # 0.07 ~ facing within 75 degrees
    return dirs[chosen], coverage


def frame(P, context=1.6, min_radius=0.0):
    """Centre and radius that frame the patch plus some surrounding surface for context."""
    c = P.mean(0)
    r = np.percentile(np.linalg.norm(P - c, axis=1), 95) if len(P) else 0.0
    return c, max(r * context, min_radius, 1e-3)


# ---------------------------------------------------------------------------
# Grid image
# ---------------------------------------------------------------------------

def layout(tile):
    """Boxes (left, bottom, w, h) of the four tiles in reading order (top-left first), and the grid side."""
    side = 2 * tile + 3 * GUTTER
    a, b = GUTTER, 2 * GUTTER + tile
    return [(a, b, tile, tile), (b, b, tile, tile), (a, a, tile, tile), (b, a, tile, tile)], side


def compose(tiles, fill):
    """Tiles (each (t, t, C)) into one square grid; empty slots and gutters take `fill`."""
    t = tiles[0].shape[0]
    boxes, side = layout(t)
    shape = (side, side) + tiles[0].shape[2:]
    grid = np.empty(shape, np.float32)
    grid[...] = fill
    for tile, (x, y, w, h) in zip(tiles, boxes):
        grid[y:y + h, x:x + w] = tile
    return grid


def cut(answer, tile, count):
    """The tiles back out of the model's answer (stretched to the grid it was sent as)."""
    boxes, side = layout(tile)
    a = resize(answer, side, side)
    return [a[y:y + h, x:x + w] for (x, y, w, h) in boxes[:count]]
