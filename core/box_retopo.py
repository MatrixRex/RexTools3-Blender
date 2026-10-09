"""Box Retopo: build a clean low poly for box-like high polys (crates, pillars, pedestals).

The high poly is read as a stack of rectangular sections along one world axis:

1. Profile: the mesh is cut into slices along the stack axis. In each slice, every one
   of the four sides (-A, +A, -B, +B of the two cross axes) is placed where the faces
   pointing that way sit, weighted by face area and biased outwards, so crack walls and
   chips don't drag it in.
2. A running median smooths the profile while keeping step edges sharp.
3. Segmenting: Douglas-Peucker finds where the profile changes; change points close
   together become one step, neighbouring sections of the same size merge, and short
   dents that come back to the same size (cracks) are dropped. Each section is constant
   or, when it clearly slopes, a linear taper.
4. Each section becomes a rectangular loop at both ends; steps become flat rings, the
   ends are capped.
5. Snap: every face plane is moved onto the high surface by casting rays along its
   normal, and each vertex goes to where its face planes meet, so sides stay flat and
   corners stay sharp (a per-vertex shrinkwrap would bend them into chips).
"""
import bmesh
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

# Cyclic so the face winding stays outward: (cross A, cross B, stack axis)
_AXES = {'X': (1, 2, 0), 'Y': (2, 0, 1), 'Z': (0, 1, 2)}
_SIDE_NORMAL_MIN = 0.75  # how squarely a face must face a side to count for it
_OUTWARD_PCT = 0.85      # area-weighted percentile, towards the outside


def read_world_mesh(obj, depsgraph):
    """World-space vertex positions and triangles of the evaluated object."""
    ev = obj.evaluated_get(depsgraph)
    me = ev.to_mesh()
    try:
        me.calc_loop_triangles()
        nv = len(me.vertices)
        co = np.empty(nv * 3)
        me.vertices.foreach_get("co", co)
        nt = len(me.loop_triangles)
        tris = np.empty(nt * 3, dtype=np.int64)
        me.loop_triangles.foreach_get("vertices", tris)
    finally:
        ev.to_mesh_clear()
    m = np.array(obj.matrix_world)
    co = co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]
    return co, tris.reshape(-1, 3)


def _wpct(v, w, q):
    order = np.argsort(v)
    v, w = v[order], w[order]
    cw = np.cumsum(w)
    return v[min(len(v) - 1, np.searchsorted(cw, cw[-1] * q))]


def _profile(c, nr, ar, h, edges):
    """Per slice, the position of each side (-A, +A, -B, +B); None if a side has no faces."""
    nb = len(edges) - 1
    zc = (edges[:-1] + edges[1:]) * 0.5
    prof = np.full((nb, 4), np.nan)
    slot = np.clip(np.searchsorted(edges, h, side='right') - 1, 0, nb - 1)
    for si, (ax, sg) in enumerate(((0, -1), (0, 1), (1, -1), (1, 1))):
        facing = nr[:, ax] * sg > _SIDE_NORMAL_MIN
        for i in range(nb):
            m = facing & (slot == i)
            if ar[m].sum() <= 0.0:
                continue
            prof[i, si] = _wpct(c[m, ax] * sg, ar[m], _OUTWARD_PCT) * sg
        ok = ~np.isnan(prof[:, si])
        if not ok.any():
            return None
        prof[:, si] = np.interp(zc, zc[ok], prof[ok, si])
    return prof


def _segments(zc, pf, tol, min_bins, gap=4):
    """Split the smoothed profile into sections: [first bin, last bin]."""
    pts = np.column_stack([zc, pf])
    nb = len(zc)
    bp = []

    def dp(a, b):
        if b <= a + 1:
            return
        t = (pts[a + 1:b, 0] - pts[a, 0]) / (pts[b, 0] - pts[a, 0])
        d = np.abs(pts[a + 1:b, 1:] - (pts[a, 1:] + t[:, None] * (pts[b, 1:] - pts[a, 1:]))).max(axis=1)
        j = int(d.argmax())
        if d[j] > tol:
            k = a + 1 + j
            dp(a, k)
            bp.append(k)
            dp(k, b)

    dp(0, nb - 1)
    groups = []
    for k in sorted(set(bp)):
        if groups and k - groups[-1][-1] <= gap:
            groups[-1].append(k)
        else:
            groups.append([k])

    bounds = [[-1]] + groups + [[nb]]
    segs = [[a[-1] + 1, b[0] - 1] for a, b in zip(bounds[:-1], bounds[1:]) if b[0] - 1 >= a[-1] + 1]
    if not segs:
        return [[0, nb - 1]]

    def level(s):
        return np.median(pf[s[0]:s[1] + 1], axis=0)

    changed = True
    while changed:
        changed = False
        for i in range(len(segs) - 1):
            if np.abs(level(segs[i]) - level(segs[i + 1])).max() < tol:
                segs[i] = [segs[i][0], segs[i + 1][1]]
                del segs[i + 1]
                changed = True
                break
        if changed:
            continue
        for i in range(1, len(segs) - 1):
            s = segs[i]
            if s[1] - s[0] + 1 < min_bins and np.abs(level(segs[i - 1]) - level(segs[i + 1])).max() < tol:
                segs[i - 1] = [segs[i - 1][0], segs[i + 1][1]]
                del segs[i:i + 2]
                changed = True
                break
    return segs


def _fit(zc, pf, seg, tol):
    """Section sides as (value at start, value at end): a taper only when it clearly slopes."""
    s, e = seg
    z = zc[s:e + 1]
    v = pf[s:e + 1]
    flat = np.median(v, axis=0)
    if e - s < 3:
        return flat, flat
    slope, icpt = np.polyfit(z - z[0], v, 1)
    run = z[-1] - z[0]
    lo, hi = flat.copy(), flat.copy()
    for k in range(4):
        if abs(slope[k] * run) > tol:
            lo[k], hi[k] = icpt[k], icpt[k] + slope[k] * run
    return lo, hi


def build_rings(co, tris, axis='Z', slices=200, tolerance=0.025, min_feature=0.06):
    """Rings (each four points in world space, bottom to top) for the high poly.

    tolerance and min_feature are fractions of the object's cross size and height.
    """
    ia, ib, ih = _AXES[axis]
    p = co[:, [ia, ib, ih]]
    t = p[tris]
    c = t.mean(axis=1)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    ar = np.linalg.norm(n, axis=1)
    keep = ar > 0
    c, n, ar = c[keep], n[keep] / ar[keep, None], ar[keep] * 0.5

    hmin, hmax = p[:, 2].min(), p[:, 2].max()
    height = hmax - hmin
    size = max(np.ptp(p[:, 0]), np.ptp(p[:, 1]))
    if height <= 0 or size <= 0:
        return None
    slices = max(16, int(slices))
    edges = np.linspace(hmin, hmax, slices + 1)
    zc = (edges[:-1] + edges[1:]) * 0.5
    prof = _profile(c, n, ar, c[:, 2], edges)
    if prof is None:
        return None

    w = max(1, int(round(slices * 0.045)))
    pf = np.array([np.median(prof[max(0, i - w):i + w + 1], axis=0) for i in range(slices)])
    tol = tolerance * size
    segs = _segments(zc, pf, tol, max(2, int(min_feature * slices)))

    def ring(z, v):
        a0, a1, b0, b1 = v
        pts = [(a0, b0, z), (a1, b0, z), (a1, b1, z), (a0, b1, z)]
        out = []
        for q in pts:
            r = [0.0, 0.0, 0.0]
            r[ia], r[ib], r[ih] = q
            out.append(r)
        return out

    fits = [_fit(zc, pf, s, tol) for s in segs]
    rings = [ring(hmin, fits[0][0])]
    for i in range(len(segs) - 1):
        zt = (zc[segs[i][1]] + zc[segs[i + 1][0]]) * 0.5
        rings.append(ring(zt, fits[i][1]))
        rings.append(ring(zt, fits[i + 1][0]))
    rings.append(ring(hmax, fits[-1][1]))
    return rings


def rings_to_bmesh(rings):
    bm = bmesh.new()
    vs = [[bm.verts.new(q) for q in r] for r in rings]
    for lo, hi in zip(vs[:-1], vs[1:]):
        for k in range(4):
            k2 = (k + 1) % 4
            bm.faces.new((lo[k], lo[k2], hi[k2], hi[k]))
    bm.faces.new(tuple(reversed(vs[0])))
    bm.faces.new(tuple(vs[-1]))
    # A step where only some sides change leaves zero-area faces: weld and drop them
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    bmesh.ops.dissolve_degenerate(bm, edges=bm.edges, dist=1e-6)
    return bm


def snap_planes(bm, co, tris, reach, samples=7):
    """Move every face plane onto the high surface, then rebuild the corners from them."""
    bvh = BVHTree.FromPolygons([Vector(v) for v in co], tris.tolist())
    bm.normal_update()
    planes = {}
    grid = np.linspace(0.1, 0.9, samples)
    for f in bm.faces:
        nrm = f.normal.copy()
        if nrm.length < 0.5:
            continue
        d0 = nrm.dot(f.calc_center_median())
        pts = [v.co.copy() for v in f.verts]
        if len(pts) == 4:
            probes = [pts[0].lerp(pts[1], u).lerp(pts[3].lerp(pts[2], u), s) for u in grid for s in grid]
        else:
            cen = f.calc_center_median()
            probes = [cen.lerp(q, s) for q in pts for s in grid]
        ds = []
        for q in probes:
            loc, hn, _i, _d = bvh.ray_cast(q + nrm * reach, -nrm, reach * 2.0)
            if loc is not None and hn.dot(nrm) > 0.5:
                ds.append(nrm.dot(loc) - d0)
        if len(ds) >= max(4, len(probes) // 4):
            planes[f.index] = (nrm, d0 + float(np.percentile(ds, 75)))
        else:
            planes[f.index] = (nrm, d0)

    new = []
    for v in bm.verts:
        rows, rhs = [], []
        for f in v.link_faces:
            if f.index in planes:
                nrm, d = planes[f.index]
                rows.append(tuple(nrm))
                rhs.append(d)
        if not rows:
            new.append(v.co.copy())
            continue
        a = np.array(rows)
        lam = 1e-4
        x = np.linalg.solve(a.T @ a + lam * np.eye(3), a.T @ np.array(rhs) + lam * np.array(v.co))
        moved = Vector(x.tolist())
        if (moved - v.co).length > reach:
            moved = v.co + (moved - v.co).normalized() * reach
        new.append(moved)
    for v, p in zip(bm.verts, new):
        v.co = p


def inset(bm, distance):
    """Push every face plane in along its normal (negative pushes out)."""
    if distance == 0.0:
        return
    bm.normal_update()
    new = []
    for v in bm.verts:
        a = np.array([tuple(f.normal) for f in v.link_faces])
        rhs = np.array([f.normal.dot(v.co) - distance for f in v.link_faces])
        lam = 1e-4
        x = np.linalg.solve(a.T @ a + lam * np.eye(3), a.T @ rhs + lam * np.array(v.co))
        new.append(Vector(x.tolist()))
    for v, p in zip(bm.verts, new):
        v.co = p
