"""Draw Retopo lasso: a closed outline on the surface, filled with quads or with rings round a pole.

The outline is kept as a dense polyline that the brushes push around. Each
rebuild resamples it to the fill's own perimeter count, so brushing and
changing the subdivision never fight each other.

Quad fill: the perimeter splits into four sides (a, b, a, b) and a Coons patch
fills them, all quads. Pole fill: rings of quads shrink toward a centre point
and the last ring closes on it with a fan of triangles. Ring: no fill, just a
band of quads along the outline, open in the middle; with no rows, only the
outline itself as a loop of edges.
"""
import numpy as np
from mathutils import Vector

from .draw_retopo import _sag, relax_grid, snap
from .draw_retopo_shapes import coons, path_length, resample

SHAPE_POINTS = 256   # outline resolution the brushes work on


class Fill:
    """A built lasso: world vertices, faces facing the viewer, and which vertices lie on the outline."""

    def __init__(self, verts, faces, border, ref=None, wires=()):
        self.verts = verts      # (n, 3) world positions
        self.faces = faces      # tuples of vertex indices
        self.border = border    # indices on the outline; these weld to open borders when added
        self.ref = ref or {}    # vertex index -> the outline point it sits on
        self.wires = list(wires)  # vertex index pairs: edges with no face, like a bare outline loop

    def edges(self, sides=None):
        """World line segments of the edges of faces with that many sides (all faces for None)."""
        seen = set()
        lines = []
        pairs = [(a, b) for f in self.faces if sides is None or len(f) == sides for a, b in zip(f, f[1:] + f[:1])]
        if sides is None:
            pairs += self.wires
        for a, b in pairs:
            key = (a, b) if a < b else (b, a)
            if key not in seen:
                seen.add(key)
                lines += [tuple(self.verts[a]), tuple(self.verts[b])]
        return lines

    def mean_edge(self):
        pairs = [(a, b) for f in self.faces for a, b in zip(f, f[1:] + f[:1])] + self.wires
        lengths = [float(np.linalg.norm(self.verts[a] - self.verts[b])) for a, b in pairs]
        return sum(lengths) / len(lengths) if lengths else 0.0


def _split(points, half):
    """Cuts along the shape's long axis for a quad fill of 2 * half perimeter points, and where side one starts."""
    pts = np.array([tuple(p) for p in points])
    centre = pts.mean(axis=0)
    _u, _s, vt = np.linalg.svd(pts - centre, full_matrices=False)
    proj = (pts - centre) @ vt[:2].T
    ext = proj.max(axis=0) - proj.min(axis=0) + 1e-9
    a = int(min(max(round(half * ext[0] / (ext[0] + ext[1])), 1), half - 1))
    start = int(np.argmin(proj[:, 0] / ext[0] + proj[:, 1] / ext[1]))
    return a, start


def _offset(surface, verts, faces, offset):
    """offset_grid for any faces: lift off the surface by offset, plus how far the faces sink under curves."""
    feet = [surface.nearest(Vector(v)) for v in verts]

    def place(extra):
        out = verts.copy()
        for k, hit in enumerate(feet):
            if hit is not None:
                out[k] = hit[0] + hit[1] * (offset + extra[k])
        return out

    extra = np.zeros(len(verts))
    lifted = place(extra)
    if surface.lift:
        for _ in range(2):
            total = np.zeros(len(verts))
            count = np.zeros(len(verts))
            for f in faces:
                ring = lifted[list(f)]
                limit = 0.5 * max(float(np.linalg.norm(p - q)) for p in ring for q in ring)
                depth = _sag(surface, Vector(ring.mean(axis=0)), limit)
                total[list(f)] += depth
                count[list(f)] += 1
            extra += total / np.maximum(count, 1)
            lifted = place(extra)
    return lifted


def _facing(verts, faces, view_dir):
    """Faces reversed if, together, they point away from the viewer."""
    normal = np.zeros(3)
    for f in faces:
        ring = verts[list(f)]
        for k in range(1, len(f) - 1):
            normal += np.cross(ring[k] - ring[0], ring[k + 1] - ring[0])
    if float(np.dot(normal, np.array(view_dir))) > 0.0:
        return [tuple(reversed(f)) for f in faces]
    return faces


class LassoBuilder:
    def __init__(self, path, edge_length, fill='QUAD'):
        self.shape = resample(path, SHAPE_POINTS, closed=True)
        el = max(edge_length, 1e-6)
        count = max(4, round(path_length(self.shape, closed=True) / el))
        self.count = count + count % 2      # perimeter vertices
        self.fill = fill
        self.centre = None                  # the pole, once dragged; otherwise the outline's middle
        self.snap_outline = True            # land the outline on the surface; off when it's mesh already there
        self.a, self.start = _split(self.outline(), self.count // 2)
        middle = sum(self.shape, Vector()) / len(self.shape)
        radius = sum((p - middle).length for p in self.shape) / len(self.shape)
        self.rings = max(1, round(radius / el))
        self.band = 2                       # rows of a ring
        self.edge_length = el

    # --- subdivision -----------------------------------------------------

    def outline(self):
        return resample(self.shape, self.count, closed=True)

    def toggle(self):
        """Tab: quad, then pole, then ring, then quad again."""
        self.fill = {'QUAD': 'POLE', 'POLE': 'RING'}.get(self.fill, 'QUAD')
        if self.fill == 'QUAD':
            self.count += self.count % 2
            self.a, self.start = _split(self.outline(), self.count // 2)

    def perimeter(self, step):
        """Wheel over the outline: more or fewer vertices round it (two at a time for quads, keeping the split)."""
        if self.fill != 'QUAD':
            self.count = max(3, min(400, self.count + step))
            return
        old = self.count
        self.count = max(4, min(400, old + 2 * step))
        half = self.count // 2
        self.a = max(1, min(half - 1, round(self.a * self.count / old)))
        self.start = round(self.start * self.count / old) % self.count

    def density(self, step):
        """Wheel: more or fewer cuts both ways (quad), rings (pole), or rows (ring; none is the bare outline)."""
        if self.fill == 'POLE':
            self.rings = max(1, min(100, self.rings + step))
            return
        if self.fill == 'RING':
            self.band = max(0, min(50, self.band + step))
            return
        b = self.count // 2 - self.a
        a, b = max(1, self.a + step), max(1, b + step)
        old = self.count
        self.a, self.count = a, 2 * (a + b)
        self.start = round(self.start * self.count / old) % self.count

    def shift(self, step):
        """Ctrl+wheel: move cuts from one direction to the other (quad), or change the spokes (pole)."""
        if self.fill != 'QUAD':
            self.count = max(3, min(400, self.count + step))
            return
        half = self.count // 2
        self.a = max(1, min(half - 1, self.a + step))

    def rotate(self, step):
        """Shift+wheel: slide where the quad fill's corners sit along the outline."""
        self.start = (self.start + step) % self.count

    # --- build -----------------------------------------------------------

    def pole(self, surface):
        if self.centre is not None:
            return self.centre
        middle = sum(self.shape, Vector()) / len(self.shape)
        return snap(surface, middle, 0.0)

    def build(self, surface, view_dir, relax=4, offset=0.0):
        outline = self.outline()
        border = [snap(surface, p, 0.0) for p in outline] if self.snap_outline else [p.copy() for p in outline]
        if self.fill == 'QUAD':
            verts, faces, ref = self._quad(surface, border, relax)
        elif self.fill == 'RING':
            verts, faces, ref = self._ring(surface, border)
        else:
            verts, faces, ref = self._pole(surface, border, relax)
        faces = _facing(verts, faces, view_dir)
        wires = [(i, (i + 1) % self.count) for i in range(self.count)] if not faces else []
        return Fill(_offset(surface, verts, faces, offset), faces, sorted(ref), ref, wires)

    def _quad(self, surface, border, relax):
        n, a = self.count, self.a
        b = n // 2 - a
        s = self.start

        def side(first, cuts, step=1):
            return [border[(s + first + step * k) % n] for k in range(cuts + 1)]

        grid = coons(side(0, a), side(a, b), side(2 * a + b, a, -1), side(n, b, -1))
        for j in range(1, b):
            for i in range(1, a):
                grid[j, i] = snap(surface, Vector(grid[j, i]), 0.0)
        grid = relax_grid(surface, grid, relax, slide_border=False)
        idx = lambda j, i: j * (a + 1) + i
        faces = [(idx(j, i), idx(j, i + 1), idx(j + 1, i + 1), idx(j + 1, i)) for j in range(b) for i in range(a)]
        # Which outline point each border vertex is, following side() above.
        ref = {}
        for i in range(a + 1):
            ref[idx(0, i)] = (s + i) % n
            ref[idx(b, i)] = (s + 2 * a + b - i) % n
        for j in range(b + 1):
            ref[idx(j, a)] = (s + a + j) % n
            ref[idx(j, 0)] = (s + n - j) % n
        return grid.reshape(-1, 3), faces, ref

    def _pole(self, surface, border, relax):
        n, rings = self.count, self.rings
        centre = self.pole(surface)
        ring = np.zeros((rings, n, 3))
        for r in range(rings):
            for i in range(n):
                p = border[i] if r == 0 else snap(surface, border[i].lerp(centre, r / rings), 0.0)
                ring[r, i] = tuple(p)
        c = np.array(tuple(centre))
        for _ in range(relax if rings > 1 else 0):
            new = ring.copy()
            for r in range(1, rings):
                inner = ring[r + 1] if r + 1 < rings else np.repeat(c[None], n, axis=0)
                avg = 0.25 * (ring[r - 1] + inner + np.roll(ring[r], 1, axis=0) + np.roll(ring[r], -1, axis=0))
                for i in range(n):
                    new[r, i] = tuple(snap(surface, Vector(avg[i]), 0.0))
            ring = new
        verts = np.concatenate([ring.reshape(-1, 3), c[None]])
        at = lambda r, i: r * n + i % n
        faces = [(at(r, i), at(r, i + 1), at(r + 1, i + 1), at(r + 1, i)) for r in range(rings - 1) for i in range(n)]
        faces += [(at(rings - 1, i), at(rings - 1, i + 1), rings * n) for i in range(n)]
        return verts, faces, {i: i for i in range(n)}

    def _ring(self, surface, border):
        """Rows of quads stepping one edge length inward from the outline, leaving the middle open.

        No rows gives the outline alone: build adds it as a loop of edges."""
        n, rows, el = self.count, self.band, self.edge_length
        middle = sum(border, Vector()) / n
        normals = []
        for i in range(n):
            hit = surface.nearest(border[i])
            tangent = border[(i + 1) % n] - border[i - 1]
            normals.append((hit[1] if hit else Vector((0.0, 0.0, 1.0))).cross(tangent).normalized())
        # One inward side for the whole outline, so concave stretches don't flip.
        if sum(nrm.dot(middle - p) for nrm, p in zip(normals, border)) < 0.0:
            normals = [-nrm for nrm in normals]
        verts = []
        for r in range(rows + 1):
            for i in range(n):
                p = border[i] if r == 0 else snap(surface, border[i] + normals[i] * el * r, 0.0)
                verts.append(tuple(p))
        at = lambda r, i: r * n + i % n
        faces = [(at(r, i), at(r, i + 1), at(r + 1, i + 1), at(r + 1, i)) for r in range(rows) for i in range(n)]
        return np.array(verts), faces, {i: i for i in range(n)}
