"""Draw Retopo quad: a four-corner patch placed by clicks and tweaked before it's added.

Corners are world positions, optionally tied to an open-border vertex of the edit
mesh. When both corners of a side sit on the same open border, that side follows
the border's own vertices and takes its edge count, so the patch joins it exactly.

The first build projects from the view. After that the patch acts like a sheet
lying on the surface: tweaks bend it from where it is, and each vertex settles
onto the surface along the patch's own normal, so the camera no longer matters.
"""
import math
from collections import deque

import numpy as np
from mathutils import Vector

from .draw_retopo import face_view, offset_grid, relax_grid, snap
from .draw_retopo_shapes import coons, resample

# Sides as (from corner, to corner): bottom, right, top, left. Corners go round the
# quad in click order, so bottom/top share the first count and right/left the second.
SIDES = ((0, 1), (1, 2), (3, 2), (0, 3))


def is_open_vert(v):
    return v.is_boundary or v.is_wire or not v.link_edges


def border_path(bm, ia, ib, limit=2000):
    """Vertices along open-border (or wire) edges from index ia to ib, shortest first; None if not connected."""
    if ia == ib:
        return None
    bm.verts.ensure_lookup_table()
    va, vb = bm.verts[ia], bm.verts[ib]
    prev = {va: None}
    queue = deque([va])
    while queue:
        v = queue.popleft()
        if v is vb:
            break
        for e in v.link_edges:
            if not (e.is_boundary or e.is_wire):
                continue
            o = e.other_vert(v)
            if o not in prev:
                prev[o] = v
                queue.append(o)
        if len(prev) > limit:
            return None
    if vb not in prev:
        return None
    path = []
    v = vb
    while v is not None:
        path.append(v)
        v = prev[v]
    return path[::-1]


def _grid_normals(grid):
    n = np.cross(np.gradient(grid, axis=1), np.gradient(grid, axis=0))
    return n / np.maximum(np.linalg.norm(n, axis=2, keepdims=True), 1e-12)


def _project_outer(surface, co, out, reach):
    """Land a point on the outside of the surface: cast from reach outside it, back along -out.

    The first front-facing hit wins, so a point bent into a hollow shell's wall comes
    back to the outer skin instead of the closer inner wall. Hits on the inside of a
    wall are skipped. Falls back to the nearest surface if it faces outward.
    """
    direction = -out
    origin = co + out * reach
    for _ in range(6):
        hit = surface.ray_cast(origin, direction)
        if hit is None or (hit[0] - co).dot(out) < -reach:
            break
        if hit[1].dot(direction) < 0.0:
            return hit[0]
        origin = hit[0] + direction * 1e-5
    near = surface.nearest(co)
    if near is not None and near[1].dot(out) > 0.0:
        return near[0]
    return co


def _settle(surface, grid, fixed, steps, outward, lead=None):
    """Project the free points onto the outer surface along the patch normals, then smooth and project again.

    outward is +1 or -1: which side of the grid's winding faces out of the surface.
    lead (per point) is how far a point may have been pushed off the surface; the
    first projection reaches that far plus two cells.
    """
    free = [(j, i) for j in range(grid.shape[0]) for i in range(grid.shape[1]) if not fixed[j, i]]
    cells = np.concatenate([np.linalg.norm(grid[:, 1:] - grid[:, :-1], axis=2).ravel(),
                            np.linalg.norm(grid[1:] - grid[:-1], axis=2).ravel()])
    near = 2.0 * max(float(cells.mean()) if cells.size else 0.0, 1e-4)

    def project(g, reach):
        # Cast along the high poly's own normal under each point. The patch normal tilts badly
        # along the edges of a patch bent round a curve, and casting along it slides points round
        # the bend; it only decides which side is outside.
        normals = _grid_normals(g) * outward
        out = g.copy()
        for j, i in free:
            co = Vector(g[j, i])
            side = Vector(normals[j, i])
            near = surface.nearest(co)
            direction = near[1] if near is not None and near[1].dot(side) > 0.2 else side
            out[j, i] = _project_outer(surface, co, direction, reach[j, i])
        return out

    first = np.full(grid.shape[:2], near) if lead is None else lead + near
    grid = project(grid, first)
    if grid.shape[0] > 2 and grid.shape[1] > 2:
        for _ in range(steps):
            new = grid.copy()
            new[1:-1, 1:-1] = 0.25 * (grid[:-2, 1:-1] + grid[2:, 1:-1] + grid[1:-1, :-2] + grid[1:-1, 2:])
            grid = project(new, np.full(grid.shape[:2], near))
    return grid


def _bump(t, peak):
    """0 at both ends, 1 at peak, smooth between: how much of a side pull each point along it takes."""
    u = t ** (math.log(0.5) / math.log(peak))
    return 4.0 * u * (1.0 - u)


def _resample(grid, rows, cols):
    """Bilinear resample of a grid to (rows + 1, cols + 1) points."""
    ob, oa = grid.shape[0] - 1, grid.shape[1] - 1
    out = np.zeros((rows + 1, cols + 1, 3))
    for j in range(rows + 1):
        v = j / rows * ob
        j0 = min(int(v), ob - 1)
        fv = v - j0
        for i in range(cols + 1):
            u = i / cols * oa
            i0 = min(int(u), oa - 1)
            fu = u - i0
            out[j, i] = ((1 - fu) * (1 - fv) * grid[j0, i0] + fu * (1 - fv) * grid[j0, i0 + 1]
                         + (1 - fu) * fv * grid[j0 + 1, i0] + fu * fv * grid[j0 + 1, i0 + 1])
    return out


class QuadBuilder:
    def __init__(self):
        self.corners = []    # world positions
        self.verts = []      # open-border vertex index per corner, or None
        self.counts = [1, 1]
        self.locked = {}     # side -> world points taken from an existing border
        self.sides = None    # last built side polylines (bottom, right, top, left)
        self.grid = None     # the patch as last shaped, before offset and facing flip
        self.base = None     # the shape tweaks bend from: the first build, then each finished corner drag
        self.flip = False    # rows were reversed so the faces point at the viewer
        self.bend = None     # (side, t, shift): a side being pulled at t by shift, on top of base
        # Editing faces already in the mesh: nothing locks to borders, and attached maps each side
        # joined to other faces to its segment count, which its vertices keep whatever the cuts.
        self.editing = False
        self.attached = {}

    def __len__(self):
        return len(self.corners)

    def add(self, co, vert=None):
        self.corners.append(co.copy())
        self.verts.append(vert)

    def pop(self):
        if self.corners:
            self.corners.pop()
            self.verts.pop()
        self.grid = None
        self.base = None
        self.bend = None

    def set(self, k, co, vert=None):
        self.corners[k] = co.copy()
        self.verts[k] = vert

    def pair_locked(self, pair):
        """The pair's cut count is set by a border it follows."""
        return not self.editing and (pair in self.locked or pair + 2 in self.locked)

    def refresh_locks(self, bm, mat_world):
        """Make sides whose two corners share an open border follow it; their counts follow too."""
        if self.editing:
            return
        self.locked = {}
        if len(self.corners) < 4:
            return
        for side, (a, b) in enumerate(SIDES):
            ia, ib = self.verts[a], self.verts[b]
            if ia is None or ib is None:
                continue
            path = border_path(bm, ia, ib)
            if path and len(path) >= 2:
                self.locked[side] = [mat_world @ v.co for v in path]
        for pair in (0, 1):
            first, second = self.locked.get(pair), self.locked.get(pair + 2)
            if first and second and len(first) != len(second):
                del self.locked[pair + 2]
            lock = self.locked.get(pair) or self.locked.get(pair + 2)
            if lock:
                self.counts[pair] = len(lock) - 1

    def auto_counts(self, edge_length):
        el = max(edge_length, 1e-6)
        c = self.corners
        for pair in (0, 1):
            if self.pair_locked(pair):
                continue
            (a0, b0), (a1, b1) = SIDES[pair], SIDES[pair + 2]
            length = 0.5 * ((c[b0] - c[a0]).length + (c[b1] - c[a1]).length)
            self.counts[pair] = max(1, min(200, round(length / el)))

    def nudge(self, pair, step):
        if self.pair_locked(pair):
            return
        low = 1
        first, second = self.attached.get(pair), self.attached.get(pair + 2)
        if first and second and max(first, second) > 1:
            low = 2   # both sides keep their vertices; one cut can't join two multi-cut sides
        self.counts[pair] = max(low, min(200, self.counts[pair] + step))

    def locked_points(self, side, n):
        """The n + 1 points a locked side gives the grid: its own, or resampled along it for another count."""
        pts = self.locked[side]
        if len(pts) != n + 1:
            pts = resample(pts, n + 1)
        return np.array([tuple(p) for p in pts])

    def pull(self, side, t, shift):
        """Bend a side like a curve: its point at t (0..1 from the side's first corner) follows shift,
        the rest eases to nothing at the corners. Sides that follow a border don't bend."""
        if side in self.locked:
            self.bend = None
        else:
            self.bend = (side, min(max(t, 0.1), 0.9), np.array(tuple(shift)))

    def _side_points(self, surface, side, n):
        if side in self.locked:
            return np.array([tuple(p) for p in self.locked[side]])
        a, b = SIDES[side]
        pa, pb = self.corners[a], self.corners[b]
        pts = [pa] + [snap(surface, pa.lerp(pb, t / n), 0.0) for t in range(1, n)] + [pb]
        return np.array([tuple(p) for p in pts])

    def build(self, surface, view_dir, relax=4, offset=0.0):
        """World grid (counts[1] + 1, counts[0] + 1, 3) of the patch, facing the viewer."""
        if len(self.corners) < 4:
            return None
        a, b = self.counts
        self.sides = [self._side_points(surface, s, self.counts[s % 2]) for s in range(4)]
        bottom, right, top, left = self.sides
        grid = coons(bottom, right, top, left)
        for j in range(1, b):
            for i in range(1, a):
                grid[j, i] = snap(surface, Vector(grid[j, i]), 0.0)
        grid = relax_grid(surface, grid, relax, slide_border=False)
        # The side facing the viewer is the outside of the surface; tweaks keep snapping to that side.
        self.flip = face_view(grid, view_dir) is not grid
        # End in the state tweaks settle to, so grabbing a corner doesn't make the patch jump.
        grid = _settle(surface, grid, self._fixed(grid), relax, self._outward())
        out = self._store(surface, grid, offset)
        self.base = grid
        return out

    def _fixed(self, grid):
        """Points tweaks never move by settling: the corners and sides that follow a border."""
        fixed = np.zeros(grid.shape[:2], dtype=bool)
        fixed[[0, 0, -1, -1], [0, -1, 0, -1]] = True
        for side, edge in ((0, (0, slice(None))), (1, (slice(None), -1)), (2, (-1, slice(None))),
                           (3, (slice(None), 0))):
            if side in self.locked:
                fixed[edge] = True
        return fixed

    def _outward(self):
        # face_view flips the rows when the winding normal points away from the viewer.
        return -1.0 if self.flip else 1.0

    def tweak(self, surface, relax=4, offset=0.0):
        """Bend the built patch to the current corners, counts and border locks, without the view.

        Corner moves and border sides become displacements along the four sides,
        spread over the inside with a Coons blend; then every free vertex settles
        along the patch normal.
        """
        a, b = self.counts
        g = self.base
        resampled = g.shape[:2] != (b + 1, a + 1)
        if resampled:
            g = _resample(g, b, a)
        current = [g[0, :], g[:, a], g[b, :], g[:, 0]]
        corner_at = [g[0, 0], g[0, a], g[b, a], g[b, 0]]
        moved = [np.array(tuple(self.corners[k])) - corner_at[k] for k in range(4)]

        def side_shift(side):
            if side in self.locked:
                return self.locked_points(side, len(current[side]) - 1) - current[side]
            k0, k1 = SIDES[side]
            t = np.linspace(0.0, 1.0, len(current[side]))[:, None]
            out = (1 - t) * moved[k0] + t * moved[k1]
            if self.bend is not None and self.bend[0] == side:
                out = out + _bump(t, self.bend[1]) * self.bend[2]
            return out

        shift = coons(side_shift(0), side_shift(1), side_shift(2), side_shift(3))
        if resampled or np.abs(shift).max() > 1e-9:
            g = _settle(surface, g + shift, self._fixed(g), relax, self._outward(),
                        lead=np.linalg.norm(shift, axis=2))
        return self._store(surface, g, offset)

    def commit(self):
        """Make the current shape the one later tweaks bend from (call when a corner drag ends).

        Each tweak starts from this base rather than from the last result, so holding
        or wiggling a corner never makes the patch creep. A side bend is baked in the same way."""
        self.base = self.grid
        self.bend = None

    def _store(self, surface, grid, offset):
        self.grid = grid
        self.sides = [grid[0, :].copy(), grid[:, -1].copy(), grid[-1, :].copy(), grid[:, 0].copy()]
        view, surface.view = surface.view, None   # offset lifts along the nearest normal, not from the view
        try:
            out = offset_grid(surface, grid.copy(), offset)
        finally:
            surface.view = view
        return out[::-1].copy() if self.flip else out
