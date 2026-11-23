"""Straighten Loops: take the wobble out of edge loops without changing the shape.

AI meshes often have loops that zigzag across the surface. The wobble is sideways,
inside the surface; the shape lives across it, along the normal. So every vertex is
corrected only in the surface direction across each loop through it, and is then put
back onto the original surface. Curvature, silhouette and volume stay where they were.

Loops: at a vertex with four edges the opposite edge (the one sharing no face with
it) carries the loop on, the way Blender's loop select walks. Boundaries and sharp
edges form their own loops.

Along a loop the target is a quadratic fitted to the vertices in a window around each
one (a Savitzky-Golay filter). A quadratic follows a bend of steady curvature exactly,
so rings around a pumpkin keep their size while the zigzag on them is removed; a
plain average would pull every ring toward the pole.

Who moves where:
- Plain vertices: sideways across each loop through them, then snapped to the surface.
- Poles (not four edges): toward the average of their neighbours, in the surface.
- Boundary and sharp-edge vertices: only along their own line, snapped back onto it,
  so mirror seams and creases stay put. Where such lines meet, vertices do not move.
"""
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.geometry import intersect_point_line

_EPS = 1e-12
_REACH = 0.5        # furthest a vertex may end up from where it started, in average edge lengths
_KEEP_AREA = 0.5    # a face may not shrink below this share of its original area
_KEEP_TILT = 0.7    # ...nor tilt further from its original normal than this cosine
_BACKTRACK = 4      # halvings tried before a move that spoils a face is dropped


def _faces_ok(v, face_ref):
    for f in v.link_faces:
        n0, a0 = face_ref[f]
        f.normal_update()
        if f.calc_area() < a0 * _KEEP_AREA or f.normal.dot(n0) < _KEEP_TILT:
            return False
    return True


def _opposite(v, e):
    """The edge at v that continues the loop coming in through e, or None."""
    if len(v.link_edges) != 4 or e.is_boundary or len(e.link_faces) != 2:
        return None
    faces = set(e.link_faces)
    for o in v.link_edges:
        if o is not e and not faces.intersection(o.link_faces) and len(o.link_faces) == 2:
            return o
    return None


def _feature_edges(bm, sharp_angle):
    feats = set()
    for e in bm.edges:
        if e.is_boundary or not e.smooth:
            feats.add(e)
        elif len(e.link_faces) == 2 and sharp_angle is not None and e.calc_face_angle(0.0) > sharp_angle:
            feats.add(e)
        elif len(e.link_faces) > 2:
            feats.add(e)
    return feats


def _walk(start_v, start_e, step):
    """Vertices from start_v along start_e, following step(v, e) -> next edge."""
    chain = [start_v]
    v, e = start_v, start_e
    seen = {start_e}
    while True:
        v = e.other_vert(v)
        if v is start_v:
            return chain, True
        chain.append(v)
        e = step(v, e)
        if e is None or e in seen:
            return chain, False
        seen.add(e)


def _trace(edges, step):
    """Split `edges` into loops, each a (verts, cyclic) pair."""
    loops, done = [], set()
    for e in edges:
        if e in done:
            continue
        a, b = e.verts
        fwd, cyc = _walk(a, e, step)
        if cyc:
            chain = fwd
        else:
            # The walk from b runs b, a, then on past a; reversed it ends a, b.
            back, _ = _walk(b, e, step)
            chain = list(reversed(back)) + fwd[2:]
        for i in range(len(chain) - (0 if cyc else 1)):
            u, w = chain[i], chain[(i + 1) % len(chain)]
            for le in u.link_edges:
                if le.other_vert(u) is w:
                    done.add(le)
        if len(chain) >= 3:
            loops.append((chain, cyc))
    return loops


def _quadratic_targets(pts, cyclic, radius):
    """Savitzky-Golay (order 2) smoothed positions; None where no window fits."""
    n = len(pts)
    out = [None] * n
    for i in range(n):
        r = radius if cyclic else min(radius, i, n - 1 - i)
        if cyclic:
            r = min(r, (n - 1) // 2)
        if r < 1:
            continue
        if r == 1:
            out[i] = (pts[(i - 1) % n] + pts[(i + 1) % n]) * 0.5
            continue
        # Weights of the order-2 Savitzky-Golay filter at the window centre.
        m = r
        norm = (2 * m - 1) * (2 * m + 1) * (2 * m + 3)
        acc = Vector()
        wsum = 0.0
        for k in range(-m, m + 1):
            w = 3.0 * (3 * m * m + 3 * m - 1 - 5 * k * k) / norm
            acc += pts[(i + k) % n] * w
            wsum += w
        out[i] = acc / wsum
    return out


class _Surface:
    """Nearest point on the original mesh, and on its original feature lines."""

    def __init__(self, bm):
        self.tree = BVHTree.FromBMesh(bm)

    def snap(self, p):
        hit = self.tree.find_nearest(p)
        return (hit[0], hit[1]) if hit[0] is not None else (p, None)


def _snap_to_polyline(p, segs):
    best, best_d = p, None
    for a, b in segs:
        q, t = intersect_point_line(p, a, b)
        if t < 0.0:
            q = a
        elif t > 1.0:
            q = b
        d = (q - p).length_squared
        if best_d is None or d < best_d:
            best, best_d = q.copy(), d
    return best


def straighten_loops(bm, verts, iterations=4, strength=0.8, radius=3, sharp_angle=None, along=0.0):
    """Straighten the loops through `verts` (a set of BMVerts of `bm`, in local space).

    radius: loop vertices on each side used for the fit; larger takes out longer wobbles.
    sharp_angle: radians; edges folded more than this are kept as feature lines (None: off).
    along: 0 keeps the spacing along loops, 1 also evens it out.
    Returns a stats dict.
    """
    verts = set(verts)
    if not verts:
        return {'moved': 0, 'loops': 0, 'max_move': 0.0}

    bm.verts.ensure_lookup_table()
    bm.normal_update()
    surface = _Surface(bm)
    orig = {v: v.co.copy() for v in bm.verts}

    feats = _feature_edges(bm, sharp_angle)
    feat_count = {v: 0 for v in bm.verts}
    for e in feats:
        for v in e.verts:
            feat_count[v] += 1

    def surface_step(v, e):
        if feat_count[v]:
            return None
        return _opposite(v, e)

    def feature_step(v, e):
        if feat_count[v] != 2:
            return None
        for o in v.link_edges:
            if o is not e and o in feats:
                return o
        return None

    surf_edges = [e for e in bm.edges if e not in feats and any(v in verts for v in e.verts)]
    feat_edges = [e for e in feats if any(v in verts for v in e.verts)]
    surf_loops = _trace(surf_edges, surface_step)
    feat_loops = _trace(feat_edges, feature_step)

    # Original feature lines each feature vertex is snapped back onto.
    feat_segs = {}
    for e in feats:
        seg = (orig[e.verts[0]], orig[e.verts[1]])
        for v in e.verts:
            feat_segs.setdefault(v, []).append(seg)
    for chain, cyc in feat_loops:
        segs = [(orig[chain[i]], orig[chain[(i + 1) % len(chain)]])
                for i in range(len(chain) - (0 if cyc else 1))]
        for v in chain:
            if feat_count[v] == 2:
                feat_segs[v] = segs

    movable = [v for v in verts if feat_count[v] in (0, 2) and not v.hide]
    reach = {v: _REACH * sum(e.calc_length() for e in v.link_edges) / max(len(v.link_edges), 1)
             for v in movable}
    face_ref = {f: (f.normal.copy(), f.calc_area()) for f in bm.faces}
    on_loop = set()
    for chain, _ in surf_loops:
        on_loop.update(chain)

    max_move = 0.0
    for _ in range(iterations):
        pos = {v: v.co.copy() for v in bm.verts}
        normal = {}
        for v in movable:
            n = Vector()
            for f in v.link_faces:
                n += f.normal * f.calc_area()
            normal[v] = n.normalized() if n.length > _EPS else Vector((0, 0, 1))

        delta = {v: Vector() for v in movable}
        hits = {v: 0 for v in movable}

        for loops, is_feat in ((surf_loops, False), (feat_loops, True)):
            for chain, cyc in loops:
                pts = [pos[v] for v in chain]
                targets = _quadratic_targets(pts, cyc, radius)
                n_pts = len(chain)
                for i, v in enumerate(chain):
                    t = targets[i]
                    if t is None or v not in delta:
                        continue
                    if is_feat != bool(feat_count[v]):
                        continue
                    prev_p = pts[(i - 1) % n_pts] if (cyc or i > 0) else pts[i]
                    next_p = pts[(i + 1) % n_pts] if (cyc or i < n_pts - 1) else pts[i]
                    tangent = next_p - prev_p
                    if tangent.length < _EPS:
                        continue
                    tangent.normalize()
                    d = t - pts[i]
                    if is_feat:
                        d = tangent * d.dot(tangent) * along + (d - tangent * d.dot(tangent))
                    else:
                        side = normal[v].cross(tangent)
                        if side.length < _EPS:
                            continue
                        side.normalize()
                        d = side * d.dot(side) + tangent * (d.dot(tangent) * along)
                    delta[v] += d
                    hits[v] += 1

        # Poles and vertices no loop reaches relax toward their neighbours, in the surface.
        for v in movable:
            if hits[v] or feat_count[v]:
                continue
            nbrs = [e.other_vert(v) for e in v.link_edges]
            if not nbrs:
                continue
            avg = sum((pos[u] for u in nbrs), Vector()) / len(nbrs)
            d = avg - pos[v]
            n = normal[v]
            delta[v] = d - n * d.dot(n)
            hits[v] = 1

        for v in movable:
            if not hits[v]:
                continue
            step = delta[v] * strength
            for _try in range(_BACKTRACK):
                p = pos[v] + step
                if feat_count[v]:
                    p = _snap_to_polyline(p, feat_segs.get(v, ()))
                else:
                    p = surface.snap(p)[0]
                off = p - orig[v]
                if off.length > reach[v]:
                    p = orig[v] + off * (reach[v] / off.length)
                    p = surface.snap(p)[0] if not feat_count[v] else p
                v.co = p
                if _faces_ok(v, face_ref):
                    break
                step = step * 0.5
            else:
                v.co = pos[v]
            max_move = max(max_move, (v.co - orig[v]).length)
        bm.normal_update()

    moved = sum(1 for v in movable if (v.co - orig[v]).length > 1e-7)
    return {'moved': moved, 'loops': len(surf_loops) + len(feat_loops), 'max_move': max_move}
