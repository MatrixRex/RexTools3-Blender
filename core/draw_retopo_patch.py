"""Draw Retopo patch edit: pick up a selected rectangle of quads for the quad tweak, and put it back.

The selection must be a grid of quads with four corners. Sides whose edges also
belong to unselected faces stay attached: they bend and move like any side, and
their vertices move with them, so only the edges joining them to the faces
around change. When the tweak gives an attached side a different cut count, its
vertices spread along the new side and the grid row next to it is zipped to them
with quads, and triangles where the counts differ.
"""
import bmesh
import numpy as np
from mathutils import Vector

from .draw_retopo import weld_border
from .draw_retopo_quad import QuadBuilder, is_open_vert
from .draw_retopo_shapes import resample


def _edge(u, v):
    for e in u.link_edges:
        if e.other_vert(u) is v:
            return e
    return None


def _across(face, u, v):
    """In a quad with edge u-v, the vertex joined to u that isn't v."""
    vs = list(face.verts)
    k = vs.index(u)
    a, b = vs[k - 1], vs[(k + 1) % 4]
    return a if b is v else b


def find_grid(faces):
    """Vertex grid [row][col] of a rectangle of quads, rows from the first corner's side; None if not one."""
    fs = set(faces)
    if not fs or any(len(f.verts) != 4 for f in fs):
        return None
    uses = {}
    for f in fs:
        for v in f.verts:
            uses[v] = uses.get(v, 0) + 1
    corners = {v for v, n in uses.items() if n == 1}
    if len(corners) != 4:
        return None

    def on_border(e):
        return sum(1 for f in e.link_faces if f in fs) == 1

    # Walk the border loop once round from a corner.
    start = next(iter(corners))
    loop, prev, v = [start], None, start
    while True:
        nexts = [e.other_vert(v) for e in v.link_edges if on_border(e)]
        if len(nexts) != 2:
            return None
        nxt = nexts[0] if nexts[0] is not prev else nexts[1]
        if nxt is start:
            break
        if len(loop) > 4 * len(uses):
            return None
        loop.append(nxt)
        prev, v = v, nxt
    at = [k for k, v in enumerate(loop) if v in corners]
    if len(at) != 4:
        return None
    cols, rows = at[1], at[2] - at[1]
    if at[3] - at[2] != cols or len(loop) - at[3] != rows or cols * rows != len(fs):
        return None

    # Grow the grid a row at a time: across each edge of the last row lies the next row.
    grid = [loop[:cols + 1]]
    used = set()
    for _j in range(rows):
        row = grid[-1]
        nxt = [None] * (cols + 1)
        for i in range(cols):
            e = _edge(row[i], row[i + 1])
            ahead = [f for f in e.link_faces if f in fs and f not in used] if e else []
            if len(ahead) != 1:
                return None
            f = ahead[0]
            used.add(f)
            for k, (u, w) in ((i, (row[i], row[i + 1])), (i + 1, (row[i + 1], row[i]))):
                o = _across(f, u, w)
                if nxt[k] is not None and nxt[k] is not o:
                    return None
                nxt[k] = o
        grid.append(nxt)
    if len(used) != len(fs):
        return None
    return grid


def _side_chains(grid):
    """Vertices along each side in QuadBuilder order: bottom, right, top, left."""
    return [list(grid[0]), [row[-1] for row in grid], list(grid[-1]), [row[0] for row in grid]]


class Patch:
    """What write-back needs to know about the picked-up faces, by index (valid until the mesh changes)."""

    def __init__(self, faces, verts, attached, links):
        self.faces = faces          # face indices of the selection
        self.verts = verts          # vertex indices of the selection, which corner snapping skips
        self.attached = attached    # side -> vertex indices along it, for sides joined to other faces
        self.links = links          # attached vertex index -> world ends of its edges to the faces around


def pick_patch(bm, mat_world):
    """A QuadBuilder holding the selected rectangle of quads, ready to tweak, and its Patch; None if not one."""
    faces = [f for f in bm.faces if f.select and not f.hide]
    grid = find_grid(faces)
    if grid is None:
        return None
    bm.verts.index_update()
    bm.faces.index_update()
    rows, cols = len(grid) - 1, len(grid[0]) - 1
    world = np.array([[tuple(mat_world @ v.co) for v in row] for row in grid])
    fs = set(faces)
    own = {v for row in grid for v in row}

    q = QuadBuilder()
    q.editing = True
    for co in (world[0, 0], world[0, -1], world[-1, -1], world[-1, 0]):
        q.add(Vector(co))
    q.counts = [cols, rows]
    attached, links = {}, {}
    for side, chain in enumerate(_side_chains(grid)):
        if any(f not in fs for a, b in zip(chain, chain[1:]) for f in _edge(a, b).link_faces):
            attached[side] = [v.index for v in chain]
            q.attached[side] = len(chain) - 1
            for v in chain:
                links[v.index] = [mat_world @ e.other_vert(v).co for e in v.link_edges
                                  if e.other_vert(v) not in own]

    # The grid winds one way or the other round its faces; outward is where the faces point.
    nmat = mat_world.to_3x3().inverted_safe().transposed()
    normal = sum((nmat @ f.normal for f in faces), Vector())
    du = world[:-1, 1:] - world[:-1, :-1]
    dv = world[1:, :-1] - world[:-1, :-1]
    q.flip = float(np.dot(np.cross(du, dv).sum(axis=(0, 1)), np.array(normal))) < 0.0
    q.grid = world
    q.base = world
    q.sides = [world[0, :].copy(), world[:, -1].copy(), world[-1, :].copy(), world[:, 0].copy()]
    return q, Patch([f.index for f in faces], {v.index for v in own}, attached, links)


def zip_rows(outer, inner):
    """Faces joining two vertex rows that run the same way and share their end links.

    Steps along both together (a quad) while their spacing agrees and along one
    alone (a triangle) where one has more vertices. Faces wind like a grid's
    with outer as the lower row.
    """
    n, m = len(outer) - 1, len(inner) - 1
    faces = []
    i = j = 0
    while i < n or j < m:
        if i == n:
            step = 'Q'
        elif j == m:
            step = 'P'
        else:
            ep = abs((i + 1) / n - j / m)
            eq = abs(i / n - (j + 1) / m)
            eb = abs((i + 1) / n - (j + 1) / m)
            step = 'B' if eb <= min(ep, eq) + 1e-9 else ('P' if ep < eq else 'Q')
        if step == 'B':
            faces.append((outer[i], outer[i + 1], inner[j + 1], inner[j]))
            i += 1
            j += 1
        elif step == 'P':
            faces.append((outer[i], outer[i + 1], inner[j]))
            i += 1
        else:
            faces.append((outer[i], inner[j + 1], inner[j]))
            j += 1
    return faces


class Plan:
    """The faces a tweaked grid becomes, before touching the mesh, so the preview can show them.

    Vertices are keys: ('old', index) for attached vertices, which stay and move,
    and ('new', j, i) for grid points that become new vertices.
    """

    def __init__(self, patch, out, flip):
        grid = out[::-1] if flip else out   # back to the side order the patch was picked up in
        rows, cols = grid.shape[0] - 1, grid.shape[1] - 1
        spots = [[(0, i) for i in range(cols + 1)], [(j, cols) for j in range(rows + 1)],
                 [(rows, i) for i in range(cols + 1)], [(j, 0) for j in range(rows + 1)]]
        self.pos = {}
        V = [[None] * (cols + 1) for _ in range(rows + 1)]
        zipped = set()
        for side, chain in patch.attached.items():
            line = [Vector(grid[j, i]) for j, i in spots[side]]
            if len(chain) != len(line):
                zipped.add(side)
                line = resample(line, len(chain))   # same ends, so the corners still meet
            for k, co in zip(chain, line):
                self.pos[('old', k)] = co
            if side in zipped:
                (j, i), (j2, i2) = spots[side][0], spots[side][-1]
                V[j][i], V[j2][i2] = ('old', chain[0]), ('old', chain[-1])
            else:
                for (j, i), k in zip(spots[side], chain):
                    V[j][i] = ('old', k)
        j0, j1 = (1 if 0 in zipped else 0), (rows - 1 if 2 in zipped else rows)
        i0, i1 = (1 if 3 in zipped else 0), (cols - 1 if 1 in zipped else cols)
        for j in range(j0, j1 + 1):
            for i in range(i0, i1 + 1):
                if V[j][i] is None:
                    V[j][i] = ('new', j, i)
                    self.pos[V[j][i]] = Vector(grid[j, i])

        # Grid winding (j, i), (j, i+1), (j+1, i+1), (j+1, i); zips on the top and left run the other way.
        polys = [((V[j][i], V[j][i + 1], V[j + 1][i + 1], V[j + 1][i]), False)
                 for j in range(j0, j1) for i in range(i0, i1)]
        row = lambda j: [V[j][i] for i in range(i0, i1 + 1)]
        col = lambda i: [V[j][i] for j in range(j0, j1 + 1)]
        for side, inner, reverse in ((0, row(j0), False), (1, col(i1), False),
                                     (2, row(j1), True), (3, col(i0), True)):
            if side in zipped:
                outer = [('old', k) for k in patch.attached[side]]
                polys += [(f, reverse) for f in zip_rows(outer, inner)]
        self.faces = [f[::-1] if reverse != flip else f for f, reverse in polys if len(set(f)) >= 3]
        # New vertices on sides with no faces beyond them; these weld to open borders in reach.
        self.free = {V[j][i] for side in range(4) if side not in patch.attached
                     for j, i in spots[side] if V[j][i] and V[j][i][0] == 'new'}
        self.links = [(self.pos[('old', k)], end) for k, ends in patch.links.items() for end in ends]

    def edges(self, sides=None):
        """World line segments of the edges of faces with that many sides (all faces for None), for drawing."""
        seen = set()
        lines = []
        for f in self.faces:
            if sides is not None and len(f) != sides:
                continue
            for a, b in zip(f, f[1:] + f[:1]):
                key = (a, b) if a < b else (b, a)
                if key not in seen:
                    seen.add(key)
                    lines += [self.pos[a], self.pos[b]]
        return lines


def apply_patch(bm, patch, plan, mat_world, weld_dist):
    """Replace the patch's faces with the plan's; returns the new faces.

    Attached vertices move to their new places, so the faces around them stretch
    to follow; new vertices on free sides weld to other open borders in reach.
    """
    mat_inv = mat_world.inverted_safe()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    verts = {}
    for key, co in plan.pos.items():
        if key[0] == 'old':
            verts[key] = bm.verts[key[1]]
    old_faces = [bm.faces[k] for k in patch.faces]
    for key, v in verts.items():
        v.co = mat_inv @ plan.pos[key]
    bmesh.ops.delete(bm, geom=old_faces, context='FACES')
    keep = set(verts.values())
    old_border = [v for v in bm.verts if is_open_vert(v) and v not in keep]
    for key, co in plan.pos.items():
        if key[0] == 'new':
            verts[key] = bm.verts.new(mat_inv @ co)

    faces = []
    for f in plan.faces:
        try:
            faces.append(bm.faces.new([verts[k] for k in f]))
        except ValueError:
            pass   # already there
    if weld_border(bm, {verts[k] for k in plan.free}, old_border, weld_dist, mat_world):
        faces = [f for f in faces if f.is_valid]
    for f in bm.faces:
        f.select = False
    for f in faces:
        f.select = True
    bm.select_flush_mode()
    return faces
