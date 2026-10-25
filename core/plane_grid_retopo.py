"""Plane Grid Retopo: a low poly for blocky high polys that aren't one stack (L-shapes,
boxes with side blocks, steps on several sides).

Like voxels, but the grid isn't uniform: its lines sit exactly on the high poly's own
big flat sides, so every cell boundary is a real face and the cells are as big as they
can be.

1. Planes: for each world axis and direction, faces pointing that way are grouped by
   position (area weighted). Groups covering enough area become planes; crack walls and
   chips are too small to count.
2. Grid: the plane positions on each axis cut the bounding box into cells.
3. Fill: each cell is sampled inside the high poly; mostly-inside cells are solid.
4. Surface: every side of a solid cell facing an empty one becomes a quad. Coplanar
   quads are merged into big faces (n-gons) and leftover in-line vertices are removed;
   with merging off the grid quads are kept, so the result is all quads.
"""
import bmesh
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

_SIDE_NORMAL_MIN = 0.8


def face_data(co, tris):
    t = co[tris]
    c = t.mean(axis=1)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    ar = np.linalg.norm(n, axis=1)
    keep = ar > 0
    return c[keep], n[keep] / ar[keep, None], ar[keep] * 0.5


def find_planes(c, n, ar, axis, tol, min_area):
    """Plane positions along one axis, from faces pointing either way along it."""
    found = []
    for sg in (-1, 1):
        sel = n[:, axis] * sg > _SIDE_NORMAL_MIN
        v = c[sel, axis]
        w = ar[sel].copy()
        while len(v):
            # Densest spot: the face with the most area within tol of it
            order = np.argsort(v)
            vs, ws = v[order], w[order]
            cw = np.concatenate([[0.0], np.cumsum(ws)])
            lo = np.searchsorted(vs, vs - tol, side='left')
            hi = np.searchsorted(vs, vs + tol, side='right')
            dens = cw[hi] - cw[lo]
            k = int(dens.argmax())
            if dens[k] < min_area:
                break
            m = np.abs(v - vs[k]) <= tol
            cv, cwt = v[m] * sg, w[m]
            o = np.argsort(cv)
            cum = np.cumsum(cwt[o])
            # Outward-biased position, so cracks inside the group don't pull it in
            pos = cv[o][min(len(o) - 1, np.searchsorted(cum, cum[-1] * 0.7))] * sg
            found.append((float(pos), float(dens[k])))
            v, w = v[~m], w[~m]
    return found


def merge_cuts(planes, tol, lo, hi):
    """Sorted cut positions, merging planes closer than tol (the bigger one wins)."""
    cuts = []
    for pos, wt in sorted(planes, key=lambda p: -p[1]):
        if all(abs(pos - q) > tol for q in cuts):
            cuts.append(pos)
    for end in (lo, hi):
        if all(abs(end - q) > tol for q in cuts):
            cuts.append(end)
    return sorted(cuts)


def _inside(bvh, p):
    loc, nrm, _i, _d = bvh.find_nearest(p)
    return loc is not None and (p - loc).dot(nrm) < 0.0


def fill_cells(bvh, cuts, samples=3, fill=0.5):
    """Boolean grid: True where a cell is mostly inside the high poly."""
    gx, gy, gz = cuts
    solid = np.zeros((len(gx) - 1, len(gy) - 1, len(gz) - 1), dtype=bool)
    f = (np.arange(samples) + 0.5) / samples
    for i in range(solid.shape[0]):
        xs = gx[i] + f * (gx[i + 1] - gx[i])
        for j in range(solid.shape[1]):
            ys = gy[j] + f * (gy[j + 1] - gy[j])
            for k in range(solid.shape[2]):
                zs = gz[k] + f * (gz[k + 1] - gz[k])
                hits = sum(_inside(bvh, Vector((x, y, z))) for x in xs for y in ys for z in zs)
                solid[i, j, k] = hits >= fill * samples ** 3
    return solid


def build_surface(cuts, solid, merge=True):
    """Boundary quads of the solid cells, merged into flat faces unless merge is off."""
    gx, gy, gz = cuts
    bm = bmesh.new()
    verts = {}

    def vert(i, j, k):
        key = (i, j, k)
        if key not in verts:
            verts[key] = bm.verts.new((gx[i], gy[j], gz[k]))
        return verts[key]

    nx, ny, nz = solid.shape

    def filled(i, j, k):
        return 0 <= i < nx and 0 <= j < ny and 0 <= k < nz and solid[i, j, k]

    # Corner offsets of the face on each side, wound so the normal points out
    sides = {
        (-1, 0, 0): ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)),
        (1, 0, 0): ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)),
        (0, -1, 0): ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)),
        (0, 1, 0): ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)),
        (0, 0, -1): ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)),
        (0, 0, 1): ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)),
    }
    for i, j, k in zip(*np.nonzero(solid)):
        for (di, dj, dk), corners in sides.items():
            if filled(i + di, j + dj, k + dk):
                continue
            bm.faces.new([vert(i + a, j + b, k + c) for a, b, c in corners])

    if not merge:
        return bm
    bm.normal_update()
    bmesh.ops.dissolve_limit(bm, angle_limit=0.01, use_dissolve_boundaries=False,
                             verts=bm.verts, edges=bm.edges)
    # Vertices left in the middle of a straight edge
    inline = [v for v in bm.verts if len(v.link_edges) == 2]
    if inline:
        bmesh.ops.dissolve_verts(bm, verts=inline)
    return bm


def build(co, tris, tolerance=0.015, min_plane=0.01, samples=3, fill=0.5, merge=True):
    """Plane-grid low poly as a bmesh in world space, or None."""
    c, n, ar = face_data(co, tris)
    lo, hi = co.min(axis=0), co.max(axis=0)
    # The thinnest side sets the scale, so close steps on a tall object stay apart
    size = float((hi - lo).min())
    if size <= 0:
        return None
    tol = tolerance * size
    min_area = min_plane * float(ar.sum())
    cuts = []
    for ax in range(3):
        planes = find_planes(c, n, ar, ax, tol, min_area)
        cuts.append(merge_cuts(planes, tol, float(lo[ax]), float(hi[ax])))
    bvh = BVHTree.FromPolygons([Vector(v) for v in co], tris.tolist())
    solid = fill_cells(bvh, cuts, samples, fill)
    if not solid.any():
        return None
    return build_surface(cuts, solid, merge)
