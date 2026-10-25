"""Region Retopo, step 2: turn the region map into a low poly.

- Corners: high-poly vertices where three or more regions meet (or two at an open
  border). Corners joined by a very short border are welded into one.
- Edges: each border between two regions, from corner to corner, straightened with
  Douglas-Peucker. Points kept on a border are shared by both regions, so the result
  is watertight. A closed border with no corners gets three.
- Faces: each region's outline, keeping only the corner and border points.
- Placement: each vertex moves to where the planes of its regions meet, so flat
  sides stay flat and corners crisp; where those planes are nearly parallel (gentle
  curves) it stays on the surface.
"""
import bmesh
import numpy as np
from mathutils import Vector


def _dp(pts, tol):
    """Indices kept by Douglas-Peucker on an open 3D polyline."""
    keep = {0, len(pts) - 1}
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        ab = pts[b] - pts[a]
        ln = float(np.dot(ab, ab))
        seg = pts[a + 1:b] - pts[a]
        if ln > 0:
            t = np.clip(seg @ ab / ln, 0.0, 1.0)
            d = np.linalg.norm(seg - t[:, None] * ab, axis=1)
        else:
            d = np.linalg.norm(seg, axis=1)
        k = int(d.argmax())
        if d[k] > tol:
            m = a + 1 + k
            keep.add(m)
            stack.append((a, m))
            stack.append((m, b))
    return sorted(keep)


def _split_pinches(poly):
    """Split an outline that passes a vertex twice (after welding) into simple loops."""
    out, stack, at = [], [], {}
    for v in poly:
        if v in at:
            k = at[v]
            loop = stack[k:]
            for w in loop[1:]:
                at.pop(w, None)
            del stack[k + 1:]
            if len(loop) >= 3:
                out.append(loop)
        else:
            at[v] = len(stack)
            stack.append(v)
    if len(stack) >= 3:
        out.append(stack)
    return out


def build(co, tris, labels, planes, tolerance, weld=None, snap=True, quads=True, stats=None):
    """Low poly bmesh in the same space as co, or None."""
    weld = tolerance * 1.5 if weld is None else weld
    nt = len(tris)

    # Directed boundary edges of every region (u -> v keeps the high poly's winding)
    edge_tris = {}
    for i, (a, b, c) in enumerate(tris.tolist()):
        for u, v in ((a, b), (b, c), (c, a)):
            edge_tris.setdefault((min(u, v), max(u, v)), []).append((i, u, v))
    region_edges = {}           # region -> {u: v}
    border = {}                 # undirected border edge -> pair of regions (or region, -1)
    vert_regions = {}
    for i in range(nt):
        for v in tris[i]:
            vert_regions.setdefault(int(v), set()).add(int(labels[i]))
    for key, owners in edge_tris.items():
        regs = {int(labels[i]) for i, _u, _v in owners}
        if len(owners) == 2 and len(regs) == 1:
            continue
        for i, u, v in owners:
            r = int(labels[i])
            region_edges.setdefault(r, {}).setdefault(u, []).append(v)
        pair = tuple(sorted(regs)) if len(regs) > 1 else (next(iter(regs)), -1)
        border[key] = pair

    # Corners: on three or more regions, or two regions plus an open edge
    open_verts = set()
    for key, owners in edge_tris.items():
        if len(owners) == 1:
            open_verts.update(key)
    corners = {v for v, regs in vert_regions.items()
               if len(regs) >= 3 or (len(regs) >= 2 and v in open_verts)}

    # Walk the border graph into chains between corners
    adj = {}
    for (u, v) in border:
        adj.setdefault(u, []).append(v)
        adj.setdefault(v, []).append(u)
    nodes = corners | {v for v, n in adj.items() if len(n) != 2}
    seen = set()
    chains = []
    for start in nodes:
        for nxt in adj.get(start, ()):
            e = (min(start, nxt), max(start, nxt))
            if e in seen:
                continue
            chain = [start, nxt]
            seen.add(e)
            prev, cur = start, nxt
            while cur not in nodes:
                step = [w for w in adj[cur] if w != prev and (min(cur, w), max(cur, w)) not in seen]
                if not step:
                    break
                prev, cur = cur, step[0]
                seen.add((min(prev, cur), max(prev, cur)))
                chain.append(cur)
            chains.append(chain)
    # Closed borders with no corner on them
    for e in border:
        if e in seen:
            continue
        loop = [e[0], e[1]]
        seen.add(e)
        prev, cur = e[0], e[1]
        while True:
            step = [w for w in adj[cur] if w != prev and (min(cur, w), max(cur, w)) not in seen]
            if not step:
                break
            prev, cur = cur, step[0]
            seen.add((min(prev, cur), max(prev, cur)))
            loop.append(cur)
        n = len(loop)
        if n >= 3:
            cuts = [loop[0], loop[n // 3], loop[(2 * n) // 3]]
            corners.update(cuts)
            chains.append(loop[:n // 3 + 1])
            chains.append(loop[n // 3:(2 * n) // 3 + 1])
            chains.append(loop[(2 * n) // 3:] + [loop[0]])

    # Border points snapped onto where their regions' planes meet: a jagged border
    # between two flat regions lines up on their intersection line, so straightening
    # it afterwards leaves only the bends that are really there
    lam = 0.05
    snapped = {}

    def place(v):
        p = snapped.get(v)
        if p is not None:
            return p
        p = co[v]
        if snap:
            # Use only planes that face clearly different ways: two gently different
            # planes (a rounded edge, a curved surface) meet far from the vertex and
            # would throw it off as a spike, so there the vertex stays on the surface
            distinct = []
            for r in vert_regions[v]:
                c, n = planes[r]
                if all(abs(float(n @ m)) < 0.966 for _c, m in distinct):   # > 15 degrees apart
                    distinct.append((c, n))
            rows = [n for _c, n in distinct]
            rhs = [float(np.dot(n, c)) for c, n in distinct]
            a = np.array(rows)
            x = np.linalg.solve(a.T @ a + lam * np.eye(3), a.T @ np.array(rhs) + lam * co[v])
            if float(np.linalg.norm(x - co[v])) <= tolerance * 3.0:
                p = x
        snapped[v] = p
        return p

    kept = set(corners)
    for ch in chains:
        kept.add(ch[0])
        kept.add(ch[-1])
        if len(ch) > 2:
            pts = np.array([place(v) for v in ch])
            for k in _dp(pts, tolerance):
                kept.add(ch[k])

    # Weld kept points joined by a short stretch of border
    parent = {v: v for v in kept}

    def find(v):
        while parent[v] != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v

    for ch in chains:
        ks = [v for v in ch if v in kept]
        for a, b in zip(ks[:-1], ks[1:]):
            if np.linalg.norm(place(a) - place(b)) < weld:
                ra, rb = find(a), find(b)
                if ra != rb:
                    # Prefer keeping the true corner as the survivor
                    if rb in corners and ra not in corners:
                        ra, rb = rb, ra
                    parent[rb] = ra

    # Region outlines. A region touching itself at a vertex has two loops through it;
    # each loop wound like the region is its own face, one wound the other way would
    # be a hole and is skipped
    faces = []
    for r, nxt in region_edges.items():
        remaining = {u: list(vs) for u, vs in nxt.items()}
        loops = []
        while remaining:
            s0 = next(iter(remaining))
            loop = [s0]
            cur = s0
            while True:
                outs = remaining.get(cur)
                if not outs:
                    break
                w = outs.pop()
                if not outs:
                    del remaining[cur]
                if w == s0:
                    break
                loop.append(w)
                cur = w
            if len(loop) >= 3:
                loops.append(loop)
        normal = planes[r][1]
        for loop in loops:
            pts = co[loop]
            newell = np.cross(pts, np.roll(pts, -1, axis=0)).sum(axis=0)
            if len(loops) > 1 and np.dot(newell, normal) < 0:
                if stats is not None:
                    stats["hole"] = stats.get("hole", 0) + 1
                continue
            poly = []
            for v in loop:
                if v in kept:
                    w = find(v)
                    if not poly or poly[-1] != w:
                        poly.append(w)
            if len(poly) > 1 and poly[0] == poly[-1]:
                poly.pop()
            for part in _split_pinches(poly):
                faces.append((r, part))

    if not faces:
        return None

    used = sorted({v for _r, p in faces for v in p})
    pos = {v: place(v) for v in used}

    bm = bmesh.new()
    bv = {v: bm.verts.new(Vector(pos[v].tolist())) for v in used}
    for _r, p in faces:
        try:
            bm.faces.new([bv[v] for v in p])
        except ValueError:
            if stats is not None:
                stats["face_fail"] = stats.get("face_fail", 0) + 1
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context='VERTS')
    bm.normal_update()
    remove_duplicate_faces(bm)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    if quads:
        tidy_quads(bm)
    return bm


def remove_duplicate_faces(bm):
    """Drop faces using exactly the same vertices as another (regions that collapsed together)."""
    bm.verts.index_update()
    seen = set()
    dupes = []
    for f in bm.faces:
        key = frozenset(v.index for v in f.verts)
        if key in seen:
            dupes.append(f)
        else:
            seen.add(key)
    if dupes:
        bmesh.ops.delete(bm, geom=dupes, context='FACES_ONLY')


def tidy_quads(bm):
    """Triangulate evenly, then pair triangles back into quads where they make a decent one.
    Same vertices and triangle count, cleaner flow, and no concave or bent n-gons."""
    bmesh.ops.triangulate(bm, faces=bm.faces[:], quad_method='BEAUTY', ngon_method='BEAUTY')
    bmesh.ops.join_triangles(bm, faces=bm.faces[:], angle_face_threshold=0.35,
                             angle_shape_threshold=0.7, cmp_seam=False, cmp_sharp=False,
                             cmp_uvs=False, cmp_vcols=False, cmp_materials=False)
    bm.normal_update()


def refine(bm, co, tris, max_error, max_rounds=8):
    """Add vertices where the low poly strays more than max_error from the high poly.

    Each round, every face with a high-poly point too far from it gets a vertex in its
    middle, pushed along the face normal onto the high surface. Flat areas already fit
    and get nothing; curved and organic areas get as many as they need, so density keeps
    following the shape. Returns the number of vertices added.
    """
    from mathutils.bvhtree import BVHTree
    high = BVHTree.FromPolygons([Vector(v) for v in co], tris.tolist())
    samples = [Vector(p) for p in np.vstack([co, co[tris].mean(axis=1)])]
    added = 0
    for _ in range(max_rounds):
        bm.faces.ensure_lookup_table()
        low = BVHTree.FromBMesh(bm)
        bad = set()
        for p in samples:
            _loc, _n, idx, dist = low.find_nearest(p)
            if idx is not None and dist > max_error:
                bad.add(idx)
        if not bad:
            break
        faces = [bm.faces[i] for i in bad if bm.faces[i].calc_area() > 0]
        if not faces:
            break
        res = bmesh.ops.poke(bm, faces=faces)
        reach = max_error * 6.0
        for v in res['verts']:
            n = sum((f.normal for f in v.link_faces), Vector()).normalized()
            best = None
            for d in (n, -n):
                loc, _hn, _i, dist = high.ray_cast(v.co, d, reach)
                if loc is not None and (best is None or dist < best[1]):
                    best = (loc, dist)
            if best is None:
                loc, _hn, _i, dist = high.find_nearest(v.co)
                if loc is not None and dist < reach:
                    best = (loc, dist)
            if best is not None:
                v.co = best[0]
        added += len(res['verts'])
        bm.normal_update()
    return added
