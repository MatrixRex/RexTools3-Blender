"""Loop Retopo: a low poly built from rings around one axis, the way an artist models a
pillar, column, statue or vase: cross-section loops stacked along the axis, joined by
quads, with triangles only where a ring gains or loses a vertex.

1. Slice the high poly with planes along the axis. Each slice gives the outline of the
   cross-section (the biggest closed loop when there are several).
2. Pick the slices that become rings: a jump between neighbouring slices is a step and
   gets a ring on each side; between steps, rings are added wherever the loft between
   the rings already chosen strays more than the tolerance from the real outline.
3. Each ring is its outline simplified to the corners (Douglas-Peucker).
4. Neighbouring rings are stitched by the minimum-cost band of quads and triangles, and
   the two end rings are capped with an n-gon.
"""
import bmesh
import numpy as np

from . import loop_slicing

# Cyclic so the ring winding stays outward: (cross A, cross B, stack axis)
_AXES = {'X': (1, 2, 0), 'Y': (2, 0, 1), 'Z': (0, 1, 2)}
_SAMPLES = 128  # points per outline when comparing outlines


# --- outline tools -----------------------------------------------------------------

def resample(pts, k=_SAMPLES):
    """k points evenly spaced along the closed outline, starting at pts[0]."""
    closed = np.vstack([pts, pts[:1]])
    seg = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = cum[-1]
    if total <= 0:
        return np.repeat(pts[:1], k, axis=0)
    s = np.linspace(0.0, total, k, endpoint=False)
    idx = np.clip(np.searchsorted(cum, s, side='right') - 1, 0, len(seg) - 1)
    t = (s - cum[idx]) / np.maximum(seg[idx], 1e-12)
    return closed[idx] + t[:, None] * (closed[idx + 1] - closed[idx])


def align(sample, ref):
    """Cyclic shift of sample that best matches ref point for point."""
    k = len(sample)
    best, best_s = None, 0
    for s in range(k):
        d = float(((np.roll(sample, -s, axis=0) - ref) ** 2).sum())
        if best is None or d < best:
            best, best_s = d, s
    return np.roll(sample, -best_s, axis=0)


def _point_to_polyline(pts, poly):
    """Distance from each of pts to the closed polyline poly."""
    a = poly
    b = np.roll(poly, -1, axis=0)
    ab = b - a
    ln = (ab * ab).sum(axis=1)
    ap = pts[:, None, :] - a[None, :, :]
    t = np.clip((ap * ab[None]).sum(axis=2) / np.maximum(ln[None], 1e-12), 0.0, 1.0)
    d = ap - t[:, :, None] * ab[None]
    return np.sqrt((d * d).sum(axis=2)).min(axis=1)


def outline_distance(a, b):
    """Largest gap between two outlines (symmetric)."""
    return max(float(_point_to_polyline(a, b).max()), float(_point_to_polyline(b, a).max()))


def simplify_closed(pts, tol):
    """Corners of a closed outline: Douglas-Peucker from the two points farthest apart."""
    c = pts.mean(axis=0)
    i0 = int(np.linalg.norm(pts - c, axis=1).argmax())
    pts = np.roll(pts, -i0, axis=0)
    i1 = int(np.linalg.norm(pts - pts[0], axis=1).argmax())
    closed = np.vstack([pts, pts[:1]])
    keep = {0, i1}
    stack = [(0, i1), (i1, len(pts))]
    while stack:
        s, e = stack.pop()
        if e <= s + 1:
            continue
        seg = closed[s + 1:e] - closed[s]
        ab = closed[e] - closed[s]
        ln = float(ab @ ab)
        if ln > 0:
            t = np.clip(seg @ ab / ln, 0.0, 1.0)
            d = np.linalg.norm(seg - t[:, None] * ab, axis=1)
        else:
            d = np.linalg.norm(seg, axis=1)
        j = int(d.argmax())
        if d[j] > tol:
            m = s + 1 + j
            keep.add(m)
            stack.append((s, m))
            stack.append((m, e))
    return pts[sorted(keep)]


# --- choosing rings ------------------------------------------------------------------

def choose_rings(samples, zc, tol, min_bins, gap=3):
    """Slice indices that become rings, as (index, 'ring' | 'step_lo' | 'step_hi') pairs.

    samples: aligned resampled outline per slice (None where the slice is empty).
    """
    valid = [i for i, s in enumerate(samples) if s is not None]
    if len(valid) < 2:
        return [(i, 'ring') for i in valid]

    # Steps: a jump between neighbouring slices with a settled outline on both sides.
    # A jump inside a run of changing slices is a steep surface, which plain rings handle
    d = [outline_distance(samples[a], samples[b]) for a, b in zip(valid[:-1], valid[1:])]
    w = 2
    jumps = []
    for k, dk in enumerate(d):
        if dk <= tol:
            continue
        before = d[max(0, k - w):k]
        after = d[k + 1:k + 1 + w]
        if all(x < tol * 0.5 for x in before) and all(x < tol * 0.5 for x in after):
            jumps.append(valid[k])
    groups = []
    for j in jumps:
        if groups and j - groups[-1][-1] <= gap:
            groups[-1].append(j)
        else:
            groups.append([j])

    # Sections between steps
    sections = []
    start = valid[0]
    for g in groups:
        end = g[0]
        sections.append([start, end])
        start = min(v for v in valid if v > g[-1])
    sections.append([start, valid[-1]])
    # Short sections are a crack or a chip: fold into the closer neighbour
    changed = True
    while changed and len(sections) > 1:
        changed = False
        for i, (s, e) in enumerate(sections):
            if e - s + 1 >= min_bins:
                continue
            cands = []
            if i > 0:
                cands.append((outline_distance(samples[sections[i - 1][1]], samples[s]), i - 1))
            if i < len(sections) - 1:
                cands.append((outline_distance(samples[e], samples[sections[i + 1][0]]), i + 1))
            if not cands:
                continue
            _d, j = min(cands)
            lo, hi = (j, i) if j < i else (i, j)
            sections[lo] = [sections[lo][0], sections[hi][1]]
            del sections[hi]
            changed = True
            break

    rings = []
    for si, (s, e) in enumerate(sections):
        inner = [v for v in valid if s <= v <= e]
        kind_lo = 'step_hi' if si > 0 else 'ring'
        kind_hi = 'step_lo' if si < len(sections) - 1 else 'ring'
        chosen = {inner[0], inner[-1]}
        stack = [(0, len(inner) - 1)]
        while stack:
            a, b = stack.pop()
            if b <= a + 1:
                continue
            ia, ib = inner[a], inner[b]
            worst, wj = 0.0, None
            for j in range(a + 1, b):
                im = inner[j]
                t = (zc[im] - zc[ia]) / (zc[ib] - zc[ia])
                interp = samples[ia] + t * (samples[ib] - samples[ia])
                d = outline_distance(samples[im], interp)
                if d > worst:
                    worst, wj = d, j
            if worst > tol and wj is not None and min(wj - a, b - wj) >= min_bins // 2:
                chosen.add(inner[wj])
                stack.append((a, wj))
                stack.append((wj, b))
        for v in sorted(chosen):
            kind = kind_lo if v == inner[0] else kind_hi if v == inner[-1] else 'ring'
            if len(inner) == 1:
                kind = 'ring'
            rings.append((v, kind))
    return rings


# --- stitching -------------------------------------------------------------------------

def _tri_area(a, b, c):
    return 0.5 * float(np.linalg.norm(np.cross(b - a, c - a)))


def stitch(bm, ra, rb):
    """Faces between ring ra (below) and ring rb (above), lists of BMVerts, wound outward."""
    m, n = len(ra), len(rb)
    pa = np.array([v.co[:] for v in ra])
    pb = np.array([v.co[:] for v in rb])
    # Start rb at the vertex nearest ra[0]
    j0 = int(np.linalg.norm(pb - pa[0], axis=1).argmin())
    rb = rb[j0:] + rb[:j0]
    pb = np.roll(pb, -j0, axis=0)
    A = lambda i: pa[i % m]
    B = lambda j: pb[j % n]

    def length(a, b):
        return float(np.linalg.norm(a - b))

    def quad_cost(i, j):
        a0, a1, b0, b1 = A(i), A(i + 1), B(j), B(j + 1)
        n1 = np.cross(a1 - a0, b1 - a0)
        n2 = np.cross(b1 - a0, b0 - a0)
        l1, l2 = np.linalg.norm(n1), np.linalg.norm(n2)
        if l1 <= 0 or l2 <= 0:
            return None
        bend = 1.0 - float(n1 @ n2) / (l1 * l2)
        if bend > 0.3:      # more than ~45 degrees between the halves: not a quad
            return None
        # A quad costs its far edge, a little less than the two triangles would
        return length(a1, b1) * (0.9 + bend)

    INF = float('inf')
    cost = np.full((m + 1, n + 1), INF)
    back = np.zeros((m + 1, n + 1), dtype=np.int8)
    cost[0, 0] = 0.0
    for i in range(m + 1):
        for j in range(n + 1):
            c = cost[i, j]
            if c == INF:
                continue
            if i < m:
                v = c + length(A(i + 1), B(j))
                if v < cost[i + 1, j]:
                    cost[i + 1, j], back[i + 1, j] = v, 1
            if j < n:
                v = c + length(A(i), B(j + 1))
                if v < cost[i, j + 1]:
                    cost[i, j + 1], back[i, j + 1] = v, 2
            if i < m and j < n:
                q = quad_cost(i, j)
                if q is not None:
                    v = c + q
                    if v < cost[i + 1, j + 1]:
                        cost[i + 1, j + 1], back[i + 1, j + 1] = v, 3
    i, j = m, n
    faces = []
    while i > 0 or j > 0:
        mv = back[i, j]
        if mv == 1:
            faces.append((ra[(i - 1) % m], ra[i % m], rb[j % n]))
            i -= 1
        elif mv == 2:
            faces.append((ra[i % m], rb[j % n], rb[(j - 1) % n]))
            j -= 1
        else:
            faces.append((ra[(i - 1) % m], ra[i % m], rb[j % n], rb[(j - 1) % n]))
            i -= 1
            j -= 1
    out = []
    for f in faces:
        if len(set(v.index for v in f)) < len(f):
            continue
        try:
            out.append(bm.faces.new(f))
        except ValueError:
            pass
    return out


# --- top level ---------------------------------------------------------------------------

def build(co, tris, axis='Z', slices=200, tolerance=0.05, min_feature=0.04, fill=1.0, caps=True):
    """Loop low poly as a bmesh in the same space as co, or None.

    tolerance and fill are fractions of the cross-section size; min_feature of the height.
    """
    ia, ib, ih = _AXES[axis]
    p = co[:, [ia, ib, ih]]
    hmin, hmax = p[:, 2].min(), p[:, 2].max()
    lo, hi = p[:, :2].min(axis=0), p[:, :2].max(axis=0)
    size = float((hi - lo).max())
    if hmax - hmin <= 0 or size <= 0:
        return None
    tol = tolerance * size
    slices = max(8, int(slices))
    eps = (hmax - hmin) * 1e-4
    zc = np.linspace(hmin + eps, hmax - eps, slices)

    cell = max(tol / 4.0, size / 220.0)
    fill_px = int(round(fill * tol / cell / 2.0))
    raster = loop_slicing.Raster(lo, hi, cell, pad=fill_px + 2)
    outlines = []
    for z in zc:
        loops = loop_slicing.slice_loops(p, tris, z, gap=tol)
        outlines.append(loop_slicing.clean_outline(loops, raster, fill_px))
    samples = []
    prev = None
    for o in outlines:
        if o is None or abs(loop_slicing._area(o)) < (tol * tol):
            samples.append(None)
            continue
        s = resample(o)
        if prev is not None:
            s = align(s, prev)
        samples.append(s)
        prev = s
    if sum(s is not None for s in samples) < 2:
        return None

    chosen = choose_rings(samples, zc, tol, max(2, int(min_feature * slices)))
    if len(chosen) < 2:
        return None

    # Each ring as {arc position: point}; arc positions index the aligned samples, so the
    # vertices come out in the same order around every ring
    ring_pts = []
    for i, _kind in chosen:
        corners = simplify_closed(outlines[i], tol)
        d = np.linalg.norm(corners[:, None, :] - samples[i][None, :, :], axis=2)
        params = d.argmin(axis=1)
        ring_pts.append({int(u): q for u, q in zip(params, corners)})
    bm = bmesh.new()
    rings = []
    for k, ((i, kind), pts) in enumerate(zip(chosen, ring_pts)):
        z = zc[i]
        if kind == 'step_lo':
            z = (zc[i] + zc[chosen[k + 1][0]]) * 0.5
        elif kind == 'step_hi':
            z = (zc[i] + zc[chosen[k - 1][0]]) * 0.5
        verts = []
        for u in sorted(pts):
            q = pts[u]
            r = [0.0, 0.0, 0.0]
            r[ia], r[ib], r[ih] = float(q[0]), float(q[1]), float(z)
            verts.append(bm.verts.new(r))
        rings.append(verts)
    bm.verts.index_update()
    for ra, rb in zip(rings[:-1], rings[1:]):
        stitch(bm, ra, rb)
    if caps:
        for ring, flip in ((rings[0], True), (rings[-1], False)):
            if len(ring) >= 3:
                try:
                    bm.faces.new(tuple(reversed(ring)) if flip else tuple(ring))
                except ValueError:
                    pass
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=tol * 0.25)
    bmesh.ops.dissolve_degenerate(bm, edges=bm.edges[:], dist=tol * 0.25)
    inline = [v for v in bm.verts if len(v.link_edges) == 2]
    if inline:
        bmesh.ops.dissolve_verts(bm, verts=inline)
    bm.normal_update()
    return bm
