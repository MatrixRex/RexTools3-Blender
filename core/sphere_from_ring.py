"""Build a half or full sphere on a closed ring of edges.

The ring's own vertices become the equator. Every dome vertex comes from a point u in the unit disc:
|u| = cos(latitude) and its direction picks a spot on the ring, so the dome follows the ring's real
outline (an oval ring gives an oval dome) and joins it exactly. The top is either a quad grid patch
(needs an even vertex count) or a triangle fan around a pole.
"""
import math

import bmesh
from mathutils import Vector


# ---------------------------------------------------------------- ring finding

def find_rings(bm):
    """Closed loops made of the selected edges, as ordered vertex lists. Returns (rings, skipped)."""
    edges = [e for e in bm.edges if e.select and not e.hide]
    adj = {}
    for e in edges:
        a, b = e.verts
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)

    rings, skipped, seen = [], 0, set()
    for start in adj:
        if start in seen:
            continue
        comp, stack = [], [start]
        seen.add(start)
        while stack:
            v = stack.pop()
            comp.append(v)
            for w in adj[v]:
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        if len(comp) < 3 or any(len(adj[v]) != 2 for v in comp):
            skipped += 1
            continue
        ring, prev, cur = [start], None, start
        while True:
            a, b = adj[cur]
            nxt = b if a is prev else a
            if nxt is start:
                break
            ring.append(nxt)
            prev, cur = cur, nxt
        rings.append(ring)
    return rings, skipped


# ---------------------------------------------------------------- ring frame

class _Frame:
    def __init__(self, ring):
        pts = [v.co.copy() for v in ring]
        n = len(pts)
        self.center = sum(pts, Vector()) / n
        normal = Vector()
        for i in range(n):  # Newell normal: follows the ring's winding
            a, b = pts[i], pts[(i + 1) % n]
            normal.x += (a.y - b.y) * (a.z + b.z)
            normal.y += (a.z - b.z) * (a.x + b.x)
            normal.z += (a.x - b.x) * (a.y + b.y)
        if normal.length < 1e-12:
            raise ValueError("ring is degenerate")
        self.normal = normal.normalized()

        self.offsets, self.heights = [], []
        for p in pts:
            d = p - self.center
            h = d.dot(self.normal)
            self.offsets.append(d - self.normal * h)
            self.heights.append(h)
        self.radius = sum(o.length for o in self.offsets) / n
        if self.radius < 1e-9:
            raise ValueError("ring has no size")

        x = self.offsets[0].normalized()
        y = self.normal.cross(x)
        raw = [math.atan2(o.dot(y), o.dot(x)) for o in self.offsets]
        # Unwrap so angles grow along the ring (the Newell normal makes the winding counter-clockwise).
        self.angles = [raw[0]]
        for a in raw[1:]:
            prev = self.angles[-1]
            while a < prev:
                a += 2.0 * math.pi
            self.angles.append(a)
        self.x, self.y = x, y

    def shape_at(self, beta):
        """Ring offset and height at disc angle beta, interpolated between the two nearest ring vertices."""
        n = len(self.angles)
        a0 = self.angles[0]
        beta = a0 + (beta - a0) % (2.0 * math.pi)
        for i in range(n):
            lo = self.angles[i]
            hi = self.angles[i + 1] if i + 1 < n else a0 + 2.0 * math.pi
            if beta <= hi or i == n - 1:
                t = 0.0 if hi - lo < 1e-12 else min(max((beta - lo) / (hi - lo), 0.0), 1.0)
                j = (i + 1) % n
                return (self.offsets[i].lerp(self.offsets[j], t),
                        self.heights[i] * (1.0 - t) + self.heights[j] * t)
        return self.offsets[0], self.heights[0]


# ---------------------------------------------------------------- dome

def _point(frame, u, side, height, col=None):
    """3D point for disc position u (2D). col: ring index when u lies on that ring vertex's column."""
    s = min(u.length, 1.0)
    if col is not None:
        off, h = frame.offsets[col], frame.heights[col]
    elif s < 1e-9:
        off, h = Vector(), 0.0
    else:
        off, h = frame.shape_at(math.atan2(u.y, u.x))
    lift = side * height * math.sqrt(max(0.0, 1.0 - s * s))
    return frame.center + off * s + frame.normal * (h * s + lift)


def _dome(bm, ring, frame, side, segments, height, cap, corner):
    """Add one dome on `side` (+1 along the ring normal, -1 against it). Returns the new faces."""
    n = len(ring)
    new_faces = []

    def face(verts):
        try:
            f = bm.faces.new(verts)
        except ValueError:  # already exists
            return
        new_faces.append(f)

    use_grid = cap == 'GRID' and n % 2 == 0 and n >= 4
    if use_grid:
        a = n // 4
        b = n // 2 - a
        bands = max(0, segments - max(a, b) // 2)
        top_lat = (math.pi / 2.0) * bands / (bands + max(a, b) / 2.0)
    else:
        bands = max(1, segments)

    def band_lat(j):
        if use_grid:
            return top_lat * j / bands if bands else 0.0
        return (math.pi / 2.0) * j / bands

    # Latitude rings; row 0 is the original ring.
    rows = [list(ring)]
    last = bands if use_grid else bands - 1
    for j in range(1, last + 1):
        s = math.cos(band_lat(j))
        row = []
        for i in range(n):
            u = Vector((math.cos(frame.angles[i]), math.sin(frame.angles[i]))) * s
            row.append(bm.verts.new(_point(frame, u, side, height, col=i)))
        rows.append(row)
    for j in range(len(rows) - 1):
        lo, hi = rows[j], rows[j + 1]
        for i in range(n):
            k = (i + 1) % n
            face((lo[i], lo[k], hi[k], hi[i]))

    top = rows[-1]
    if not use_grid:
        pole = bm.verts.new(_point(frame, Vector(), side, height))
        for i in range(n):
            face((top[i], top[(i + 1) % n], pole))
        return new_faces

    # Quad grid cap: an a x b grid whose border is the top ring, interior by a Coons patch in disc space.
    s_top = math.cos(band_lat(bands)) if bands else 1.0
    ring_idx = [(corner + i) % n for i in range(n)]
    border = [top[i] for i in ring_idx]
    uv = [Vector((math.cos(frame.angles[i]), math.sin(frame.angles[i]))) * s_top for i in ring_idx]

    def bottom(i): return i
    def right(j): return a + j
    def topside(i): return 2 * a + b - i
    def left(j): return (n - j) % n

    grid = [[None] * (b + 1) for _ in range(a + 1)]
    for i in range(a + 1):
        grid[i][0] = border[bottom(i)]
        grid[i][b] = border[topside(i)]
    for j in range(b + 1):
        grid[0][j] = border[left(j)]
        grid[a][j] = border[right(j)]
    p00, p10, p11, p01 = uv[0], uv[a], uv[a + b], uv[2 * a + b]
    for i in range(1, a):
        u_ = i / a
        for j in range(1, b):
            v_ = j / b
            p = ((1 - v_) * uv[bottom(i)] + v_ * uv[topside(i)]
                 + (1 - u_) * uv[left(j)] + u_ * uv[right(j)]
                 - ((1 - u_) * (1 - v_) * p00 + u_ * (1 - v_) * p10
                    + u_ * v_ * p11 + (1 - u_) * v_ * p01))
            grid[i][j] = bm.verts.new(_point(frame, p, side, height))
    for i in range(a):
        for j in range(b):
            face((grid[i][j], grid[i + 1][j], grid[i + 1][j + 1], grid[i][j + 1]))
    return new_faces


def _free_side(ring, frame):
    """+1 or -1: the side of the ring plane with no faces on it yet (+1 when unclear)."""
    ring_set = set(ring)
    score = 0.0
    for f in {f for v in ring for f in v.link_faces}:
        if sum(1 for v in f.verts if v in ring_set) >= 2:
            score += (f.calc_center_median() - frame.center).dot(frame.normal)
    return -1 if score > 1e-9 else 1


def build_spheres(bm, rings, full=False, segments=0, height=1.0, cap='GRID', corner=0, flip=False):
    """Build a dome (or two) on each ring. Returns (new_faces, rings_done, notes)."""
    all_faces, done, notes = [], 0, []
    for ring in rings:
        try:
            frame = _Frame(ring)
        except ValueError:
            notes.append("degenerate ring")
            continue
        n = len(ring)
        segs = segments if segments > 0 else max(2, n // 4)
        if cap == 'GRID' and n % 2:
            notes.append(f"{n}-vertex ring is odd, used a pole cap")

        template = None
        for f in {f for v in ring for f in v.link_faces}:
            template = f
            break

        sides = (1, -1) if full else (_free_side(ring, frame) * (-1 if flip else 1),)
        for side in sides:
            faces = _dome(bm, ring, frame, side, segs, height * frame.radius, cap, corner)
            # Outward = away from a point below the dome's base (works for flat domes too).
            ref = frame.center - frame.normal * (side * frame.radius)
            for f in faces:
                if template is not None:
                    f.material_index = template.material_index
                    f.smooth = template.smooth
                else:
                    f.smooth = True
                f.normal_update()
                if f.normal.dot(f.calc_center_median() - ref) < 0:
                    f.normal_flip()
            all_faces.extend(faces)
        done += 1
    return all_faces, done, notes
