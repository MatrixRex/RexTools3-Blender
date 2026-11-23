"""Draw Retopo: surface snapping and patch building for the live stroke tool.

Everything here works in world space. The edit mesh is read and written through
bmesh by the operator; these helpers only take and return positions.
"""
import math

import numpy as np
from bpy_extras import view3d_utils
from mathutils import Vector
from mathutils.bvhtree import BVHTree


class ViewProjector:
    """Rays from the current view through world points, for projecting generated points onto the surface."""

    def __init__(self, rv3d, tolerance, max_angle):
        vi = rv3d.view_matrix.inverted()
        self.perspective = rv3d.is_perspective
        self.eye = vi.translation.copy()
        self.forward = -(vi.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
        self.far = max(1000.0, rv3d.view_distance * 100.0)
        self.tolerance = tolerance
        self.min_cos = math.cos(math.radians(max_angle))

    def ray(self, co):
        if self.perspective:
            return self.eye, (co - self.eye).normalized()
        return co - self.forward * self.far, self.forward


class Surface:
    """The high poly the retopo snaps to: every visible mesh except the one being edited."""

    view = None  # ViewProjector while drawing; None snaps to the nearest surface only
    lift = True  # raise vertices so faces sit on curved surfaces instead of cutting under them

    def __init__(self, context, exclude):
        depsgraph = context.evaluated_depsgraph_get()
        self.targets = []
        for obj in context.visible_objects:
            if obj.type != 'MESH' or obj == exclude or obj.mode == 'EDIT':
                continue
            try:
                bvh = BVHTree.FromObject(obj, depsgraph)
            except Exception:
                continue
            mw = obj.matrix_world.copy()
            mi = mw.inverted_safe()
            self.targets.append((bvh, mw, mi, mi.to_3x3(), mw.to_3x3().inverted_safe().transposed()))

    def __bool__(self):
        return bool(self.targets)

    def ray_cast(self, origin, direction):
        """Closest hit along a world ray: (location, normal, distance) or None."""
        best = None
        for bvh, mw, mi, mi3, nmat in self.targets:
            lo = mi @ origin
            ld = mi3 @ direction
            loc, nor, _idx, _d = bvh.ray_cast(lo, ld.normalized())
            if loc is None:
                continue
            wloc = mw @ loc
            dist = (wloc - origin).length
            if best is None or dist < best[2]:
                best = (wloc, (nmat @ nor).normalized(), dist)
        return best

    def set_view(self, rv3d, tolerance, max_angle):
        self.view = ViewProjector(rv3d, tolerance, max_angle)

    def place(self, co):
        """Put a generated point on the surface: projected from the view, nearest only as a fallback.

        Falls back to the nearest surface when the view ray misses, when it hits the
        surface at a grazing angle (steeper than the view's max angle), or when it
        lands on something far in front of the point (an ear or limb in the way).
        """
        view = self.view
        if view is not None:
            origin, direction = view.ray(co)
            hit = self.ray_cast(origin, direction)
            if hit is not None and abs(hit[1].dot(direction)) >= view.min_cos:
                jump = (hit[0] - co).length
                if jump <= view.tolerance:
                    return hit[0], hit[1]
                near = self.nearest(co)
                if near is None or jump <= 3.0 * (near[0] - co).length:
                    return hit[0], hit[1]
                return near
        return self.nearest(co)

    def nearest(self, co):
        """Closest surface point to a world position: (location, normal) or None."""
        best = None
        best_d = None
        for bvh, mw, mi, mi3, nmat in self.targets:
            loc, nor, _idx, _d = bvh.find_nearest(mi @ co)
            if loc is None:
                continue
            wloc = mw @ loc
            d = (wloc - co).length_squared
            if best_d is None or d < best_d:
                best_d = d
                best = (wloc, (nmat @ nor).normalized())
        return best


def view_ray(region, rv3d, xy):
    origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, xy)
    direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, xy)
    return origin, direction


def to_screen(region, rv3d, co):
    return view3d_utils.location_3d_to_region_2d(region, rv3d, co)


def seg_dist(p, a, b):
    """Distance from p to segment ab, and how far along it (0..1) the closest point is."""
    ab = b - a
    t = 0.0 if ab.length_squared == 0 else max(0.0, min(1.0, (p - a).dot(ab) / ab.length_squared))
    return (p - (a + ab * t)).length, t


def point_in_polygon(p, pts):
    """Whether 2D point p lies inside the closed polygon pts (even-odd rule)."""
    inside = False
    for a, b in zip(pts, pts[1:] + pts[:1]):
        if (a.y > p.y) != (b.y > p.y) and p.x < a.x + (p.y - a.y) * (b.x - a.x) / (b.y - a.y):
            inside = not inside
    return inside


def snap(surface, co, offset):
    hit = surface.place(co)
    if hit is None:
        return co
    loc, nor = hit
    return loc + nor * offset if offset else loc


def relax_grid(surface, grid, steps, slide_border=True):
    """Smooth a (rows, cols, 3) grid on the surface, snapping it back after each pass.

    Corners never move. With slide_border the sides slide along themselves (evening
    their spacing), otherwise the whole border stays put and only the inside moves.
    """
    ny, nx = grid.shape[0] - 1, grid.shape[1] - 1
    for _ in range(steps):
        new = grid.copy()
        if ny > 1 and nx > 1:
            new[1:-1, 1:-1] = 0.25 * (grid[:-2, 1:-1] + grid[2:, 1:-1] + grid[1:-1, :-2] + grid[1:-1, 2:])
        if slide_border:
            if nx > 1:
                new[[0, -1], 1:-1] = 0.5 * (grid[[0, -1], :-2] + grid[[0, -1], 2:])
            if ny > 1:
                new[1:-1, [0, -1]] = 0.5 * (grid[:-2, [0, -1]] + grid[2:, [0, -1]])
        for j in range(ny + 1):
            for i in range(nx + 1):
                if (j in (0, ny)) and (i in (0, nx)):
                    continue
                if not slide_border and (j in (0, ny) or i in (0, nx)):
                    continue
                new[j, i] = snap(surface, Vector(new[j, i]), 0.0)
        grid = new
    return grid


def _sag(surface, co, limit):
    """How far a point sits below the surface (0 when above), capped at limit."""
    hit = surface.nearest(co)
    if hit is None:
        return 0.0
    return min(max(0.0, -(co - hit[0]).dot(hit[1])), limit)


def offset_grid(surface, grid, offset):
    """Lift grid points off the surface along its normal by the offset.

    With surface.lift, each point also rises by the average amount the faces
    around it sink below the surface. Flat faces between points on a curve cut
    under it like chords of a circle; this puts the faces back on the surface.
    """
    rows, cols = grid.shape[:2]
    feet = [[surface.nearest(Vector(grid[j, i])) for i in range(cols)] for j in range(rows)]

    def place(extra):
        out = grid.copy()
        for j in range(rows):
            for i in range(cols):
                hit = feet[j][i]
                if hit is not None:
                    out[j, i] = hit[0] + hit[1] * (offset + extra[j, i])
        return out

    extra = np.zeros((rows, cols))
    lifted = place(extra)
    if surface.lift and rows > 1 and cols > 1:
        for _ in range(2):   # a second pass catches what corner and border points miss
            total = np.zeros((rows, cols))
            count = np.zeros((rows, cols))
            for j in range(rows - 1):
                for i in range(cols - 1):
                    quad = (lifted[j, i], lifted[j + 1, i], lifted[j, i + 1], lifted[j + 1, i + 1])
                    limit = 0.5 * float(np.linalg.norm(quad[3] - quad[0]))
                    depth = _sag(surface, Vector(0.25 * sum(quad)), limit)
                    total[j:j + 2, i:i + 2] += depth
                    count[j:j + 2, i:i + 2] += 1
            extra += total / np.maximum(count, 1)
            lifted = place(extra)
    grid[:] = lifted
    return grid


def face_view(grid, view_dir):
    """Flip the grid's rows when its faces would point away from the viewer."""
    du = grid[:-1, 1:] - grid[:-1, :-1]
    dv = grid[1:, :-1] - grid[:-1, :-1]
    normal = np.cross(du, dv).sum(axis=(0, 1))
    if float(np.dot(normal, np.array(view_dir))) > 0.0:
        return grid[::-1].copy()
    return grid


def add_grid(bm, grid, mat_inv, weld_dist, mat_world):
    """Add the grid to the edit bmesh as quads and weld its border to open borders already there.

    Faces wind counter-clockwise on screen, so they face the viewer. Each border
    vertex of the new patch merges into the closest open-border vertex of the
    existing mesh within weld_dist (world units). Returns the new faces.
    """
    import bmesh

    old_border = [v for v in bm.verts if v.is_boundary or v.is_wire or not v.link_edges]
    ny, nx = grid.shape[0] - 1, grid.shape[1] - 1
    verts = [[bm.verts.new(mat_inv @ Vector(grid[j, i])) for i in range(nx + 1)] for j in range(ny + 1)]
    faces = []
    for j in range(ny):
        for i in range(nx):
            faces.append(bm.faces.new((verts[j][i], verts[j][i + 1], verts[j + 1][i + 1], verts[j + 1][i])))

    border = set()
    for j in range(ny + 1):
        border.add(verts[j][0]); border.add(verts[j][nx])
    for i in range(nx + 1):
        border.add(verts[0][i]); border.add(verts[ny][i])
    if weld_border(bm, border, old_border, weld_dist, mat_world):
        faces = [f for f in faces if f.is_valid]
    match_winding(bm, faces)
    return faces


def add_fill(bm, fill, mat_inv, weld_dist, mat_world, keep=None):
    """add_grid for any faces (a draw_retopo_lasso.Fill): adds them and welds the outline to open borders.

    keep maps fill vertex indices to vertices already in the mesh, used as they are.
    Two neighbours of a face mapped to the same vertex merge, so a quad becomes a triangle.
    """
    keep = keep or {}
    old_border = [v for v in bm.verts if v.is_boundary or v.is_wire or not v.link_edges]
    verts = [keep[k] if k in keep else bm.verts.new(mat_inv @ Vector(co)) for k, co in enumerate(fill.verts)]
    for a, b in getattr(fill, 'wires', ()):
        if bm.edges.get((verts[a], verts[b])) is None:
            bm.edges.new((verts[a], verts[b]))
    faces = []
    for f in fill.faces:
        ring = [verts[k] for k in f]
        ring = [v for n, v in enumerate(ring) if v is not ring[n - 1]]
        if len(set(ring)) < 3:
            continue
        try:
            faces.append(bm.faces.new(ring))
        except ValueError:
            pass
    free = {verts[k] for k in fill.border if k not in keep}
    if weld_border(bm, free, old_border, weld_dist, mat_world):
        faces = [f for f in faces if f.is_valid]
    match_winding(bm, faces)
    return faces


def match_winding(bm, faces):
    """Turn new faces round if they wind against the faces they join.

    Neighbouring faces run along a shared edge in opposite directions; when most
    shared edges disagree, the new faces were built facing the other way.
    """
    import bmesh

    new = set(faces)
    vote = 0
    for f in faces:
        for loop in f.loops:
            for other in loop.edge.link_loops:
                if other.face not in new:
                    vote += 1 if other.vert is not loop.vert else -1
    if vote < 0:
        bmesh.ops.reverse_faces(bm, faces=faces)


def weld_border(bm, verts, old_border, weld_dist, mat_world):
    """Merge each of verts into the closest of old_border within weld_dist (world units). True if any merged."""
    import bmesh

    if not old_border or weld_dist <= 0:
        return False
    from mathutils.kdtree import KDTree
    kd = KDTree(len(old_border))
    for k, v in enumerate(old_border):
        kd.insert(mat_world @ v.co, k)
    kd.balance()
    targetmap = {}
    for v in verts:
        co, k, d = kd.find(mat_world @ v.co)
        if co is not None and d <= weld_dist:
            targetmap[v] = old_border[k]
    if targetmap:
        bmesh.ops.weld_verts(bm, targetmap=targetmap)
    return bool(targetmap)


def relax_verts(bm, verts_weights, surface, mat_world, mat_inv, offset=0.0):
    """Move each vertex toward the average of its neighbours by its weight, then snap it back.

    Open-border vertices only average with their border neighbours, so borders
    smooth along themselves instead of shrinking inward.
    """
    moves = []
    for v, w in verts_weights:
        if v.is_boundary:
            nbrs = [e.other_vert(v) for e in v.link_edges if e.is_boundary]
        else:
            nbrs = [e.other_vert(v) for e in v.link_edges]
        if len(nbrs) < 2:
            continue
        avg = sum((n.co for n in nbrs), Vector()) / len(nbrs)
        moves.append((v, v.co.lerp(avg, w)))
    for v, co in moves:
        v.co = mat_inv @ snap(surface, mat_world @ co, offset)
    if not surface.lift:
        return
    # Same lift as offset_grid: raise each moved vertex by how far its faces sink below the surface.
    lifts = []
    for v, _co in moves:
        depths = []
        for f in v.link_faces:
            ring = [mat_world @ fv.co for fv in f.verts]
            limit = 0.5 * max((a - b).length for a in ring for b in ring)
            depths.append(_sag(surface, mat_world @ f.calc_center_median(), limit))
        if depths:
            lifts.append((v, sum(depths) / len(depths)))
    for v, depth in lifts:
        hit = surface.nearest(mat_world @ v.co)
        if hit is not None and depth > 0.0:
            v.co = mat_inv @ (hit[0] + hit[1] * (offset + depth))
