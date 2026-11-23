"""Smart Orbit: choose an orbit pivot that forgives sloppy aim, and turn the view around it.

Blender's auto depth trusts the one pixel under the cursor, so a cursor that slips onto something far away (or
off the mesh) swings the view around the wrong point. Here the hit under the cursor only becomes the pivot when
its depth is close to where the user is working (the "reference"):

  reference  the last pivot while the camera has stayed roughly where that orbit left it; otherwise the
             view's centre if a surface on screen is at about its depth; otherwise the typical depth of
             what is on screen (median of a grid of rays)
  HIT        the surface under the cursor is not much farther than the reference: orbit around it
  SNAP       it is not (or the cursor is off the mesh), but a surface a few pixels away is: orbit around that
  KEPT       neither: keep orbiting around the reference point

Everything is in world space. Depth is the distance in front of the view's eye along the view direction.
"""
import math

from bpy_extras import view3d_utils
from mathutils import Quaternion, Vector

HIT, SNAP, KEPT = 'HIT', 'SNAP', 'KEPT'

_GRID = 7                  # rays per side of the on-screen grid that finds the typical depth
_GRID_INSET = 0.12         # keep the grid off the region's edges
_RING_COUNT = 8            # rays per ring around the cursor
_TRUST_TRAVEL = 0.5        # the last pivot is trusted until the eye moves this far (in pivot depths)

_MAX_SKIPS = 16            # surfaces that are not shown a ray may pass through before giving up

_memory = {}               # rv3d pointer -> (pivot, eye, span) left by the last orbit in that view


class ViewRays:
    """Casts rays from a 3D View into the scene and measures depth in that view."""

    def __init__(self, context, region, rv3d, space):
        self.scene = context.scene
        self.depsgraph = context.evaluated_depsgraph_get()
        self.region = region
        self.space = space
        self.rv3d = rv3d
        inverse = rv3d.view_matrix.inverted()
        self.eye = inverse.translation.copy()
        self.forward = -(inverse.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
        self.perspective = rv3d.is_perspective
        self.clip_start = space.clip_start
        self.clip_end = space.clip_end
        # What "one unit of working distance" means for the depth test in an orthographic view.
        self.ortho_span = rv3d.view_distance

    def depth(self, point):
        return (point - self.eye).dot(self.forward)

    def on_screen(self, point):
        """True when the point is in front of the eye and inside the region."""
        if self.perspective and self.depth(point) <= self.clip_start:
            return False
        xy = view3d_utils.location_3d_to_region_2d(self.region, self.rv3d, point)
        return xy is not None and 0 <= xy.x <= self.region.width and 0 <= xy.y <= self.region.height

    def ray(self, xy):
        """(origin, direction, reach) of the view ray through a region pixel, clipped like the viewport."""
        direction = view3d_utils.region_2d_to_vector_3d(self.region, self.rv3d, xy)
        origin = view3d_utils.region_2d_to_origin_3d(self.region, self.rv3d, xy)
        if self.perspective:
            facing = max(direction.dot(self.forward), 1e-6)
            return origin + direction * (self.clip_start / facing), direction, self.clip_end / facing
        # Orthographic views see behind the eye plane too: start a full clip distance back.
        origin = origin + self.forward * (self.depth(origin) * -1.0 - self.clip_end)
        return origin, direction, self.clip_end * 2.0

    def _shown(self, obj):
        """False for objects the ray hits but this viewport does not show as a surface: ones outside its
        local view (or hidden for this viewport only), and ones displayed as wire or bounds."""
        obj = obj.original
        return obj.display_type not in {'WIRE', 'BOUNDS'} and obj.visible_in_viewport_get(self.space)

    def cast(self, xy):
        """(point, depth) of the first visible surface through a region pixel, or None."""
        origin, direction, reach = self.ray(xy)
        for _ in range(_MAX_SKIPS):
            hit, location, _normal, _index, obj, _matrix = self.scene.ray_cast(
                self.depsgraph, origin, direction, distance=reach)
            if not hit:
                return None
            if self._shown(obj):
                return location, self.depth(location)
            # Carry on from just behind the surface that is not shown.
            step = (location - origin).length + max(1e-4, reach * 1e-6)
            origin = origin + direction * step
            reach -= step
            if reach <= 0.0:
                return None
        return None

    def at_depth(self, xy, depth):
        """The point through a region pixel that lies at a given depth."""
        direction = view3d_utils.region_2d_to_vector_3d(self.region, self.rv3d, xy)
        origin = view3d_utils.region_2d_to_origin_3d(self.region, self.rv3d, xy)
        facing = max(direction.dot(self.forward), 1e-6)
        return origin + direction * ((depth - self.depth(origin)) / facing)

    def similar(self, depth, reference, tolerance):
        """True when two depths are about the same working distance."""
        if self.perspective:
            return reference > 0.0 and reference / tolerance <= depth <= reference * tolerance
        return abs(depth - reference) <= (tolerance - 1.0) * self.ortho_span

    def acceptable(self, depth, reference, tolerance):
        """True when a surface at this depth may become the pivot, given the reference depth.

        Only surfaces much farther than the reference are refused. Something nearer and under the cursor is
        big on screen and rarely an accident.
        """
        if self.perspective:
            return reference <= 0.0 or depth <= reference * tolerance
        return depth - reference <= (tolerance - 1.0) * self.ortho_span


def _median(values):
    values = sorted(values)
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else 0.5 * (values[mid - 1] + values[mid])


def _trusted_pivot(rays, key):
    """The last pivot of this view, while the camera is still roughly where that orbit left it."""
    entry = _memory.get(key)
    if entry is None:
        return None
    pivot, eye, span = entry
    if (rays.eye - eye).length > _TRUST_TRAVEL * span or not rays.on_screen(pivot):
        return None
    return pivot


def _screen_focus(rays, cursor_depths, tolerance):
    """Where the user seems to be working when there is no trusted pivot, or None for an empty view.

    The view's own centre if some surface on screen is at about its depth (the user framed or zoomed onto
    it). A centre left hanging in empty space says nothing, so then it is the centre of the view at the
    typical depth of what is on screen.
    """
    w, h = rays.region.width, rays.region.height
    depths = []
    for i in range(_GRID):
        for j in range(_GRID):
            fx = _GRID_INSET + (1.0 - 2.0 * _GRID_INSET) * i / (_GRID - 1)
            fy = _GRID_INSET + (1.0 - 2.0 * _GRID_INSET) * j / (_GRID - 1)
            hit = rays.cast((w * fx, h * fy))
            if hit is not None:
                depths.append(hit[1])
    depths.extend(cursor_depths)
    if not depths:
        return None
    centre = rays.rv3d.view_location.copy()
    centre_depth = rays.depth(centre)
    if any(rays.similar(d, centre_depth, tolerance) for d in depths):
        return centre
    return rays.at_depth((w * 0.5, h * 0.5), _median(depths))


def _ring_hits(rays, mouse, radius):
    """Surfaces a few pixels around the cursor: [(pixel distance, point, depth)], nearest first."""
    hits = []
    if radius <= 0.0:
        return hits
    for ring, scale in enumerate((0.5, 1.0)):
        for k in range(_RING_COUNT):
            angle = 2.0 * math.pi * (k + 0.5 * ring) / _RING_COUNT
            r = radius * scale
            hit = rays.cast((mouse[0] + r * math.cos(angle), mouse[1] + r * math.sin(angle)))
            if hit is not None:
                hits.append((r, hit[0], hit[1]))
    hits.sort(key=lambda h: h[0])
    return hits


def pick_pivot(rays, mouse, radius, tolerance):
    """Pivot for an orbit that starts with the cursor at a region pixel: (point, HIT | SNAP | KEPT)."""
    key = rays.rv3d.as_pointer()
    under = rays.cast(mouse)
    ring = _ring_hits(rays, mouse, radius)
    reference = _trusted_pivot(rays, key)
    if reference is None:
        cursor_depths = [h[2] for h in ring] + ([under[1]] if under is not None else [])
        reference = _screen_focus(rays, cursor_depths, tolerance)
    if reference is None:
        reference = rays.rv3d.view_location.copy()
    ref_depth = rays.depth(reference)

    if under is not None and rays.acceptable(under[1], ref_depth, tolerance):
        return under[0], HIT
    for _distance, point, depth in ring:
        if rays.acceptable(depth, ref_depth, tolerance):
            return point, SNAP
    return reference, KEPT


def remember(rv3d, pivot):
    """Record the pivot and where the eye ended up, so the next orbit can tell if the camera has moved on."""
    eye = rv3d.view_matrix.inverted().translation.copy()
    forward = -(rv3d.view_rotation @ Vector((0.0, 0.0, 1.0)))
    span = (pivot - eye).dot(forward) if rv3d.is_perspective else rv3d.view_distance
    _memory[rv3d.as_pointer()] = (pivot.copy(), eye, max(abs(span), 1e-6))


def forget():
    _memory.clear()


def center_on_depth(rv3d, pivot):
    """Slide the view's centre along the line of sight to the pivot's depth (perspective only).

    The picture does not change, but zooming then slows down at the pivot instead of at wherever the centre
    used to be. Blender's own auto depth does the same.
    """
    if not rv3d.is_perspective:
        return
    back = rv3d.view_rotation @ Vector((0.0, 0.0, 1.0))
    eye = rv3d.view_location + back * rv3d.view_distance
    depth = (eye - pivot).dot(back)
    if depth <= 1e-4:
        return
    rv3d.view_distance = depth
    rv3d.view_location = eye - back * depth


def rotate_about(rv3d, pivot, rotation):
    """Turn the view by a world-space rotation around a world point."""
    turned = rotation @ rv3d.view_rotation
    turned.normalize()
    rv3d.view_location = pivot + rotation @ (rv3d.view_location - pivot)
    rv3d.view_rotation = turned


def turntable(rv3d, dx, dy, sensitivity, reverse):
    """Rotation for a mouse move in turntable style: yaw around world Z, pitch around the view's right."""
    right = rv3d.view_rotation @ Vector((1.0, 0.0, 0.0))
    yaw = Quaternion((0.0, 0.0, 1.0), -dx * sensitivity * reverse)
    pitch = Quaternion(right, dy * sensitivity)
    return yaw @ pitch


def trackball(rv3d, dx, dy, sensitivity):
    """Rotation for a mouse move in trackball style: around the screen axis square to the drag."""
    length = math.hypot(dx, dy)
    if length == 0.0:
        return Quaternion()
    axis = rv3d.view_rotation @ Vector((dy, -dx, 0.0))
    return Quaternion(axis.normalized(), length * sensitivity)
