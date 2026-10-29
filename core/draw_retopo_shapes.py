"""Draw Retopo shapes: turn a stroke or a lasso into a quad grid on the surface.

Every builder returns world positions shaped (rows + 1, cols + 1, 3), or None when
the gesture doesn't land on the surface. draw_retopo.add_grid turns them into faces.
"""
import numpy as np
from mathutils import Vector

from .draw_retopo import face_view, offset_grid, relax_grid, snap


def coons(bottom, right, top, left):
    """Fill four boundary polylines with a grid (len(left), len(bottom), 3).

    bottom and top run left to right, left and right run bottom to top, and the
    ends meet at the corners. Inside points are blended from all four sides.
    """
    bottom, right, top, left = (np.asarray(x, dtype=float) for x in (bottom, right, top, left))
    a, b = len(bottom) - 1, len(left) - 1
    p00, p10, p01, p11 = bottom[0], bottom[-1], top[0], top[-1]
    grid = np.zeros((b + 1, a + 1, 3))
    for j in range(b + 1):
        v = j / b
        for i in range(a + 1):
            u = i / a
            grid[j, i] = ((1 - v) * bottom[i] + v * top[i] + (1 - u) * left[j] + u * right[j]
                          - ((1 - u) * (1 - v) * p00 + u * (1 - v) * p10 + (1 - u) * v * p01 + u * v * p11))
    return grid


def path_length(points, closed=False):
    total = sum((points[k + 1] - points[k]).length for k in range(len(points) - 1))
    if closed and len(points) > 2:
        total += (points[0] - points[-1]).length
    return total


def resample(points, count, closed=False):
    """count points evenly spaced along a polyline (a closed one doesn't repeat its start)."""
    pts = list(points) + ([points[0]] if closed else [])
    seg = [(pts[k + 1] - pts[k]).length for k in range(len(pts) - 1)]
    total = sum(seg)
    if total <= 0.0:
        return [pts[0].copy() for _ in range(count)]
    step = total / (count if closed else max(count - 1, 1))
    out = []
    k, walked = 0, 0.0
    for n in range(count):
        target = n * step
        while k < len(seg) - 1 and walked + seg[k] < target:
            walked += seg[k]
            k += 1
        t = 0.0 if seg[k] <= 0.0 else min(1.0, (target - walked) / seg[k])
        out.append(pts[k].lerp(pts[k + 1], t))
    return out


def strip_grid(surface, path, edge_length, width, view_dir, relax=4, offset=0.0):
    """A strip of quads centred on a stroke: columns run along it, rows across its width."""
    el = max(edge_length, 1e-6)
    length = path_length(path)
    if len(path) < 2 or length < el * 0.5:
        return None
    n = max(1, min(400, round(length / el)))
    m = max(1, min(100, round(width / el)))
    centres = [snap(surface, c, 0.0) for c in resample(path, n + 1)]

    grid = np.zeros((m + 1, n + 1, 3))
    for k, c in enumerate(centres):
        tangent = centres[min(k + 1, n)] - centres[max(k - 1, 0)]
        hit = surface.nearest(c)
        normal = hit[1] if hit is not None else -view_dir
        side = normal.cross(tangent)
        if side.length_squared < 1e-12:
            side = (-view_dir).cross(tangent)
        side.normalize()
        for j in range(m + 1):
            grid[j, k] = snap(surface, c + side * ((j / m) - 0.5) * width, 0.0)

    grid = relax_grid(surface, grid, relax)
    return offset_grid(surface, face_view(grid, view_dir), offset)


def lasso_grid(surface, path, edge_length, view_dir, relax=4, offset=0.0):
    """Fill a closed stroke with a quad grid (a Coons patch over four sides of its outline).

    The outline is split into four sides whose counts follow the shape's long and
    short axes, so opposite sides match and the inside is all quads. The outline
    stays where it was drawn; only the inside is relaxed.
    """
    el = max(edge_length, 1e-6)
    if len(path) < 3:
        return None
    total = max(4, round(path_length(path, closed=True) / el))
    total += total % 2
    half = total // 2

    pts = np.array([tuple(p) for p in path])
    centre = pts.mean(axis=0)
    _u, _s, vt = np.linalg.svd(pts - centre, full_matrices=False)
    proj = (pts - centre) @ vt[:2].T
    ext = proj.max(axis=0) - proj.min(axis=0) + 1e-9
    a = int(min(max(round(half * ext[0] / (ext[0] + ext[1])), 1), half - 1))
    b = half - a

    border = [snap(surface, p, 0.0) for p in resample(path, total, closed=True)]
    bproj = (np.array([tuple(p) for p in border]) - centre) @ vt[:2].T
    s0 = int(np.argmin(bproj[:, 0] / ext[0] + bproj[:, 1] / ext[1]))

    def side(start, count, step=1):
        return [border[(s0 + start + step * k) % total] for k in range(count + 1)]

    grid = coons(side(0, a), side(a, b), side(2 * a + b, a, -1), side(total, b, -1))
    for j in range(1, b):
        for i in range(1, a):
            grid[j, i] = snap(surface, Vector(grid[j, i]), 0.0)

    grid = relax_grid(surface, grid, relax, slide_border=False)
    return offset_grid(surface, face_view(grid, view_dir), offset)
