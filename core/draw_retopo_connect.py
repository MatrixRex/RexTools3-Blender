"""Draw Retopo connect: bridge two open borders, or fill a hole in the retopo, with a click or two.

Borders are the open edges of the edit mesh, walked into loops. A click on a
border takes the span between the corners on either side of it. A bridge joins
two spans with rows of quads, zipping with triangles where their vertex counts
differ. A hole fill is a lasso fill whose outline is the hole's own vertices.
"""
import math

import numpy as np
from mathutils import Vector

from .draw_retopo import snap
from .draw_retopo_lasso import Fill, LassoBuilder, _facing, _offset, _split
from .draw_retopo_patch import zip_rows
from .draw_retopo_shapes import resample

CORNER_ANGLE = math.radians(40.0)   # a border turning more than this at a vertex ends a span there


def border_loops(bm):
    """Every open border of the mesh, wire loops included: (vertices in order, closed)."""
    left = {e for e in bm.edges if e.is_boundary or e.is_wire}
    loops = []
    while left:
        e = left.pop()
        start, v = e.verts
        loop, closed = [start, v], False
        while True:
            nxt = next((x for x in v.link_edges if x in left), None)
            if nxt is None:
                break
            left.discard(nxt)
            v = nxt.other_vert(v)
            if v is start:
                closed = True
                break
            loop.append(v)
        loops.append((loop, closed))
    return loops


def _is_corner(loop, closed, k):
    if not closed and k in (0, len(loop) - 1):
        return True
    v = loop[k]
    if len(v.link_faces) == 1:   # the corner of a grid patch
        return True
    a, b = v.co - loop[k - 1].co, loop[(k + 1) % len(loop)].co - v.co
    return a.length > 0 and b.length > 0 and a.angle(b) > CORNER_ANGLE


def span(loop, closed, edge, grow=0):
    """Loop indices of the span round border edge (loop[edge], loop[edge + 1]): out to the corners on either
    side, then grown (or shrunk) by grow vertices at each end. Never the whole of a closed loop."""
    n = len(loop)
    limit = n - 1 if closed else n
    lo, hi = edge, edge + 1      # unwrapped indices; loop[k % n]
    while hi - lo + 1 < limit and not _is_corner(loop, closed, lo % n) and (closed or lo > 0):
        lo -= 1
    while hi - lo + 1 < limit and not _is_corner(loop, closed, hi % n) and (closed or hi < n - 1):
        hi += 1
    for _ in range(abs(grow)):
        if grow > 0:
            if hi - lo + 1 < limit and (closed or lo > 0):
                lo -= 1
            if hi - lo + 1 < limit and (closed or hi < n - 1):
                hi += 1
        elif hi - lo > 1:
            if lo < edge:
                lo += 1
            if hi - lo > 1 and hi > edge + 1:
                hi -= 1
    return [k % n for k in range(lo, hi + 1)]


def edge_runs(count, closed, edges):
    """Contiguous runs of the selected edges of one border loop of count vertices, as vertex index lists.

    Edge k joins vertices k and k + 1. A closed loop with every edge selected is
    returned as one run of all its vertices, flagged whole.
    """
    edges = set(edges)
    total = count if closed else count - 1
    if closed and len(edges) >= total:
        return [(list(range(count)), True)]
    runs = []
    for k in sorted(edges):
        before = (k - 1) % count if closed else k - 1
        if before in edges:
            continue   # not where a run starts
        verts, e = [k], k
        while e in edges:
            verts.append((e + 1) % count)
            e = (e + 1) % count if closed else e + 1
        runs.append((verts, False))
    return runs


class Bridge:
    """Rows of quads between two spans of border vertices (world points, as picked)."""

    def __init__(self, a, b, edge_length):
        self.a = list(a)
        # Run b the same way as a, so the bridge doesn't twist.
        straight = (a[0] - b[0]).length + (a[-1] - b[-1]).length
        crossed = (a[0] - b[-1]).length + (a[-1] - b[0]).length
        self.b_reversed = crossed < straight
        self.b = list(reversed(b)) if self.b_reversed else list(b)
        gap = sum((p - q).length for p, q in zip(resample(self.a, 8), resample(self.b, 8))) / 8
        self.rows = max(1, min(100, round(gap / max(edge_length, 1e-6))))

    def density(self, step):
        self.rows = max(1, min(100, self.rows + step))

    def build(self, surface, view_dir, offset=0.0):
        """A Fill; ref maps its first and last rows to ('a', k) and ('b', k) along the picked spans."""
        n, m, rows = len(self.a) - 1, len(self.b) - 1, self.rows
        half = (rows - 1) // 2     # rows up to here follow a's count, the rest b's; they zip in the middle
        verts, index, ref = [], [], {}
        for r in range(rows + 1):
            count = n if r <= half else m
            side_a = self.a if count == n else resample(self.a, count + 1)
            side_b = self.b if count == m else resample(self.b, count + 1)
            row = []
            for i in range(count + 1):
                if r == 0:
                    co, ref[len(verts)] = self.a[i], ('a', i)
                elif r == rows:
                    co, ref[len(verts)] = self.b[i], ('b', i)
                else:
                    co = snap(surface, side_a[i].lerp(side_b[i], r / rows), 0.0)
                row.append(len(verts))
                verts.append(tuple(co))
            index.append(row)
        faces = []
        for r in range(rows):
            if r == half:
                faces += zip_rows(index[r], index[r + 1])
            else:
                faces += [(index[r][i], index[r][i + 1], index[r + 1][i + 1], index[r + 1][i])
                          for i in range(len(index[r]) - 1)]
        verts = np.array(verts)
        faces = _facing(verts, faces, view_dir)
        # The open sides of the bridge weld to other borders they land on.
        sides = [index[r][0] for r in range(1, rows)] + [index[r][-1] for r in range(1, rows)]
        return Fill(_offset(surface, verts, faces, offset), faces, sides, ref)


class HoleFill(LassoBuilder):
    """A lasso fill whose outline is a hole's own border; those vertices stay where they are.

    The perimeter can't change, so the wheel moves cuts between the two directions
    (quad) or sets the rings (pole). A quad fill needs an even perimeter: an odd one
    gets one extra point that merges back into its neighbour as a triangle.
    """

    def __init__(self, points, edge_length, fill='QUAD'):
        self.points = [p.copy() for p in points]
        self.shape = self.points
        self.fill = fill
        self.centre = None
        self.snap_outline = False
        self.inserted = None
        self.count = len(self.outline())
        self.a, self.start = _split(self.outline(), self.count // 2)
        middle = sum(self.points, Vector()) / len(self.points)
        radius = sum((p - middle).length for p in self.points) / len(self.points)
        self.rings = max(1, round(radius / max(edge_length, 1e-6)))

    def outline(self):
        pts = list(self.points)
        self.inserted = None
        if self.fill == 'QUAD' and len(pts) % 2:
            k = max(range(len(pts)), key=lambda i: (pts[(i + 1) % len(pts)] - pts[i]).length)
            pts.insert(k + 1, pts[k].lerp(pts[(k + 1) % len(pts)], 0.5))
            self.inserted = k + 1
        return pts

    def toggle(self):
        self.fill = 'POLE' if self.fill == 'QUAD' else 'QUAD'
        self.count = len(self.outline())
        if self.fill == 'QUAD':
            self.a, self.start = _split(self.outline(), self.count // 2)

    def density(self, step):
        if self.fill == 'POLE':
            self.rings = max(1, min(100, self.rings + step))
        else:
            self.a = max(1, min(self.count // 2 - 1, self.a + step))

    def shift(self, step):
        pass   # the spokes are the hole's own vertices

    def point_of(self, k):
        """Index into points for outline point k; the extra point of an odd quad fill maps to its neighbour."""
        if self.inserted is not None and k >= self.inserted:
            return k - 1
        return k

    def owner(self, k):
        """(run, vertex) outline point k stays on; a hole has one run, its loop."""
        return 0, self.point_of(k)



class ChainFill(HoleFill):
    """A fill closed round one or two runs of border vertices by straight sides between their ends.

    One run is a U, an L or a notch, closed across its open ends. Two runs (picked
    as a bridge's sides) are closed by a side at each end, so the area between them
    fills with quads or rings round a pole instead of a strip. The runs' vertices
    stay; the closing sides get new ones. In quad fill the closing sides line up
    as whole sides of the grid when the counts allow, so the fill is all quads.

    runs go round the outline in order: with two, the second runs back toward the
    first one's start.
    """

    def __init__(self, surface, runs, edge_length, fill='QUAD'):
        self.surface = surface
        self.runs = [[p.copy() for p in run] for run in runs]
        el = max(edge_length, 1e-6)
        self.fill = fill
        self.centre = None
        self.snap_outline = False
        self.inserted = None
        nxt = lambda r: self.runs[(r + 1) % len(self.runs)][0]
        self.cuts = [max(1, round((run[-1] - nxt(r)).length / el)) for r, run in enumerate(self.runs)]
        self._layout()
        middle = sum(self.points, Vector()) / len(self.points)
        radius = sum((p - middle).length for p in self.points) / len(self.points)
        self.rings = max(1, round(radius / el))

    def _layout(self):
        edges = [len(run) - 1 for run in self.runs]
        aligned = False
        if self.fill == 'QUAD':
            if len(self.runs) == 2 and edges[0] == edges[1]:
                self.cuts[1] = self.cuts[0]   # opposite sides of one grid
                aligned = True
            elif (sum(edges) + sum(self.cuts)) % 2:
                self.cuts[-1] += 1 if self.cuts[-1] == 1 else -1   # quads need an even perimeter
            if len(self.runs) == 1 and edges[0] - self.cuts[0] >= 2:
                aligned = True
        self.points, self.owners = [], []
        for r, run in enumerate(self.runs):
            for j, p in enumerate(run):
                self.points.append(p)
                self.owners.append((r, j))
            end, start, cuts = run[-1], self.runs[(r + 1) % len(self.runs)][0], self.cuts[r]
            for i in range(1, cuts):
                self.points.append(snap(self.surface, end.lerp(start, i / cuts), 0.0))
                self.owners.append(None)
        self.shape = self.points
        self.count = len(self.points)
        if self.fill == 'QUAD':
            if aligned and len(self.runs) == 2:
                self.a, self.start = edges[0], 0              # the runs are opposite sides
            elif aligned:
                self.a, self.start = self.cuts[0], edges[0]   # the closing side is one side
            else:
                self.a, self.start = _split(self.points, self.count // 2)

    def outline(self):
        self.inserted = None
        return list(self.points)

    def owner(self, k):
        return self.owners[k]

    def toggle(self):
        self.fill = 'POLE' if self.fill == 'QUAD' else 'QUAD'
        self._layout()

    def density(self, step):
        """Wheel: cuts along the closing sides (quad), or rings (pole)."""
        if self.fill == 'POLE':
            self.rings = max(1, min(100, self.rings + step))
            return
        jump = 2 if len(self.runs) == 1 else 1   # one closing side moves two at a time to stay all quads
        self.cuts = [max(1, c + jump * step) for c in self.cuts]
        self._layout()

    def shift(self, step):
        """Ctrl+wheel in pole fill: cuts along the closing sides one at a time."""
        if self.fill == 'POLE':
            self.cuts = [max(1, c + step) for c in self.cuts]
            self._layout()


# --- rings -------------------------------------------------------------------


def is_ring(loop, closed):
    """A closed border with no patch corners on it: the rim of a hole, of a ring of faces, or a wire loop."""
    return closed and len(loop) >= 3 and all(len(v.link_faces) != 1 for v in loop)


def _ccw(points, centre, u, v):
    """Whether a closed loop runs counter-clockwise in the plane (centre, u, v)."""
    flat = [((p - centre).dot(u), (p - centre).dot(v)) for p in points]
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(flat, flat[1:] + flat[:1]))
    return area > 0.0


def _inside(point, loop, centre, u, v):
    flat = [((p - centre).dot(u), (p - centre).dot(v)) for p in loop]
    x, y = (point - centre).dot(u), (point - centre).dot(v)
    inside = False
    for (ax, ay), (bx, by) in zip(flat, flat[1:] + flat[:1]):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def _align(outer, inner):
    """How far to rotate inner so its start pairs with outer's (it already runs the same way round)."""
    samples = 16
    a = resample(outer, samples, closed=True)
    best, best_cost = 0, None
    for s in range(len(inner)):
        b = resample(inner[s:] + inner[:s], samples, closed=True)
        cost = sum((p - q).length for p, q in zip(a, b))
        if best_cost is None or cost < best_cost:
            best, best_cost = s, cost
    return best


class RingConnect:
    """Rows of quads from one ring to the rings inside it.

    With one inner ring the band between them is bridged directly. With more, a
    divider runs from a shared hub point out to the outer ring between each pair
    of neighbouring inner rings, so every inner ring gets its own region of the
    outer ring to bridge to. Counts that differ zip with triangles mid-band.

    outer and inners are closed loops of world points; the fill's ref maps a vertex
    to ('o', k) on the outer ring or ('i', ring, k) on an inner one.
    """

    def __init__(self, surface, outer, inners, edge_length):
        self.surface = surface
        self.outer = [p.copy() for p in outer]
        self.inners = [[p.copy() for p in ring] for ring in inners]
        self.el = max(edge_length, 1e-6)
        self.extra_rows = 0
        self.extra = {}
        self.valid = self._plan()

    def density(self, step):
        self.extra_rows += step

    def _plan(self):
        pts = np.array([tuple(p) for p in self.outer])
        centre = pts.mean(axis=0)
        _u, _s, vt = np.linalg.svd(pts - centre, full_matrices=False)
        c, u, v = Vector(centre), Vector(vt[0]), Vector(vt[1])
        self.plane = (c, u, v)
        # Every loop of keys runs counter-clockwise in this plane.
        self.outer_order = list(range(len(self.outer)))
        if not _ccw(self.outer, c, u, v):
            self.outer_order.reverse()
        self.inner_order = []
        for ring in self.inners:
            order = list(range(len(ring)))
            if not _ccw(ring, c, u, v):
                order.reverse()
            self.inner_order.append(order)
            if not _inside(sum(ring, Vector()) / len(ring), self.outer, c, u, v):
                return False
        return True

    def _key_point(self, key):
        if key[0] == 'o':
            return self.outer[key[1]]
        if key[0] == 'i':
            return self.inners[key[1]][key[2]]
        return self.extra[key]

    def _regions(self):
        """(outer-side loop of keys, inner ring index) per region, both counter-clockwise."""
        outer_keys = [('o', k) for k in self.outer_order]
        if len(self.inners) == 1:
            return [(outer_keys, 0)]
        _c, u, v = self.plane
        middles = [sum(r, Vector()) / len(r) for r in self.inners]
        hub = snap(self.surface, sum(middles, Vector()) / len(middles), 0.0)
        self.extra[('c',)] = hub
        angle = lambda p: math.atan2((p - hub).dot(v), (p - hub).dot(u))
        rings = sorted(range(len(self.inners)), key=lambda r: angle(middles[r]))
        ring_angles = [angle(middles[r]) for r in rings]
        outer_angles = [angle(self.outer[k]) for k in self.outer_order]
        dividers = []
        for j in range(len(rings)):
            a, b = ring_angles[j], ring_angles[(j + 1) % len(rings)]
            mid = a + ((b - a) % (2 * math.pi)) / 2
            off = lambda x: abs((x - mid + math.pi) % (2 * math.pi) - math.pi)
            end = min(range(len(outer_keys)), key=lambda k: off(outer_angles[k]))
            target = self.outer[self.outer_order[end]]
            cuts = max(1, round((target - hub).length / self.el))
            keys = []
            for t in range(1, cuts):
                key = ('d', j, t)
                self.extra[key] = snap(self.surface, hub.lerp(target, t / cuts), 0.0)
                keys.append(key)
            dividers.append((end, keys))   # from the hub outward, stopping short of the outer ring
        regions = []
        n = len(outer_keys)
        for j, ring in enumerate(rings):
            (start, out_keys), (stop, back_keys) = dividers[j - 1], dividers[j]
            arc = [outer_keys[(start + t) % n] for t in range(((stop - start) % n) + 1)]
            regions.append(([('c',)] + out_keys + arc + back_keys[::-1], ring))
        return regions

    def build(self, view_dir, offset=0.0):
        if not self.valid:
            return None
        self.extra = {}
        keys, verts, faces, ref = {}, [], [], {}

        def index(key, co=None):
            if key not in keys:
                keys[key] = len(verts)
                verts.append(tuple(co if co is not None else self._key_point(key)))
                if key[0] == 'o':
                    ref[keys[key]] = ('o', key[1])
                elif key[0] == 'i':
                    ref[keys[key]] = ('i', key[1], key[2])
            return keys[key]

        for region, (loop, ring) in enumerate(self._regions()):
            outer_pts = [self._key_point(k) for k in loop]
            inner_keys = [('i', ring, k) for k in self.inner_order[ring]]
            turn = _align(outer_pts, [self._key_point(k) for k in inner_keys])
            inner_keys = inner_keys[turn:] + inner_keys[:turn]
            inner_pts = [self._key_point(k) for k in inner_keys]
            n, m = len(loop), len(inner_keys)
            gap = sum((p - q).length for p, q in zip(resample(outer_pts, 12, closed=True),
                                                     resample(inner_pts, 12, closed=True))) / 12
            rows = max(1, round(gap / self.el) + self.extra_rows)
            half = (rows - 1) // 2
            grid = []
            for r in range(rows + 1):
                count = n if r <= half else m
                if r == 0:
                    grid.append([index(k) for k in loop])
                elif r == rows:
                    grid.append([index(k) for k in inner_keys])
                else:
                    a = resample(outer_pts, count, closed=True)
                    b = resample(inner_pts, count, closed=True)
                    grid.append([index(('r', region, r, i), snap(self.surface, a[i].lerp(b[i], r / rows), 0.0))
                                 for i in range(count)])
            for r in range(rows):
                low, high = grid[r], grid[r + 1]
                if r == half:
                    faces += zip_rows(low + low[:1], high + high[:1])
                else:
                    faces += [(low[i], low[(i + 1) % len(low)], high[(i + 1) % len(high)], high[i])
                              for i in range(len(low))]
        verts = np.array(verts)
        faces = _facing(verts, faces, view_dir)
        return Fill(_offset(self.surface, verts, faces, offset), faces, [], ref)
