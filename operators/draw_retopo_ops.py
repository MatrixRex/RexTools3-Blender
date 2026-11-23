import bmesh
import bpy
import numpy as np
from bpy.types import Operator
from mathutils import Vector
from mathutils.geometry import intersect_line_plane

from ..core import draw_retopo, draw_retopo_shapes, notify
from ..core.draw_retopo_patch import Plan, apply_patch
from ..core.draw_retopo_quad import QuadBuilder, is_open_vert
from .draw_retopo_connect_mode import CONNECT_STATES, ConnectMode
from .draw_retopo_lasso_mode import LASSO_STATES, LassoTweakMode
from ..ui.draw_retopo_overlay import MODE_NAMES as _MODE_NAMES, PICK_PX as _PICK_PX, DrawRetopoOverlay

_NAV_EVENTS = {
    'MIDDLEMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM', 'MOUSEROTATE', 'MOUSESMARTZOOM',
    'NUMPAD_0', 'NUMPAD_1', 'NUMPAD_2', 'NUMPAD_3', 'NUMPAD_4', 'NUMPAD_5', 'NUMPAD_6',
    'NUMPAD_7', 'NUMPAD_8', 'NUMPAD_9', 'NUMPAD_PERIOD', 'NUMPAD_PLUS', 'NUMPAD_MINUS',
    'NDOF_MOTION', 'NDOF_BUTTON_MENU', 'NDOF_BUTTON_FIT', 'HOME',
}
_UNDO_LIMIT = 50
_MODE_KEYS = {'ONE': 'RECT', 'TWO': 'STRIP', 'THREE': 'LASSO', 'FOUR': 'CONNECT'}

class DrawRetopoModal(ConnectMode, LassoTweakMode, DrawRetopoOverlay):
    """The Draw Retopo modal, shared by the operators that run it.

    A plain mixin: Blender can't register a subclass of an already registered
    operator, so each operator takes this with Operator instead.
    """
    NAV_EVENTS = _NAV_EVENTS

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (context.mode == 'EDIT_MESH' and obj is not None and obj.type == 'MESH'
                and context.area is not None and context.area.type == 'VIEW_3D')

    # --- lifecycle -------------------------------------------------------

    def invoke(self, context, event):
        self.obj = context.active_object
        self.surface = draw_retopo.Surface(context, self.obj)
        if not self.surface:
            notify.warning("Draw Retopo needs another visible mesh to draw on")
            return {'CANCELLED'}

        self.props = context.scene.rex_draw_retopo_props
        self.region = context.region
        self.rv3d = context.region_data
        self.state = 'IDLE'
        self.mouse = Vector((event.mouse_region_x, event.mouse_region_y))
        self.mods = (event.shift, event.ctrl)
        self.preview = None
        self.preview_counts = (0, 0)
        self.path2d = []
        self.path3d = []
        self.quad = QuadBuilder()
        self.hover = None        # ('CORNER', k) or ('SIDE', k) while tweaking a quad
        self.hover_at = 0.0      # fractional vertex index along the hovered side
        self.hover_vert = None   # world position of the open-border vertex a click would snap to
        self.drag = None
        self.lasso = None        # draw_retopo_lasso.LassoBuilder while tweaking a lasso outline
        self.fill = None         # its built fill
        self.lasso_drag = None
        self._connect_reset()
        self.stroke_changed = False
        self.undo_stack = []
        self.patch = None        # draw_retopo_patch.Patch when tweaking faces already in the mesh
        self.plan = None         # draw_retopo_patch.Plan: the faces the patch tweak will make
        self.exit_with = None    # set to end the tool from inside the quad states

        self.window = context.window
        self._cursor = None
        if not self._begin(context):
            return {'CANCELLED'}
        self._h3d = bpy.types.SpaceView3D.draw_handler_add(self.draw_3d, (), 'WINDOW', 'POST_VIEW')
        self._h2d = bpy.types.SpaceView3D.draw_handler_add(self.draw_2d, (), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _begin(self, context):
        """Hook for tools that start in another state; False cancels before anything is drawn."""
        return True

    def finish(self, context):
        self._set_cursor(None)
        for h in ('_h3d', '_h2d'):
            handle = getattr(self, h, None)
            if handle is not None:
                bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
                setattr(self, h, None)
        for snap in self.undo_stack:
            snap.free()
        self.undo_stack = []
        if context.area:
            context.area.tag_redraw()

    def cancel(self, context):
        self.finish(context)

    # --- events ----------------------------------------------------------

    def modal(self, context, event):
        if context.mode != 'EDIT_MESH' or context.active_object != self.obj:
            self.finish(context)
            return {'FINISHED'}
        context.area.tag_redraw()

        self.mouse = Vector((event.mouse_region_x, event.mouse_region_y))
        self.mods = (event.shift, event.ctrl)
        inside = 0 <= self.mouse.x < self.region.width and 0 <= self.mouse.y < self.region.height

        if self.state in {'PLACE', 'TWEAK', 'DRAG', 'BEND'}:
            result = self._modal_quad(event, inside)
            if self.exit_with:
                self.finish(context)
                return {self.exit_with}
            return result
        if self.state == 'PATH':
            return self._modal_path(event)
        if self.state in CONNECT_STATES:
            return self._modal_connect(event, inside)
        if self.state in LASSO_STATES:
            return self._modal_lasso(event, inside)
        if self.state in {'RELAX', 'ERASE'}:
            if event.type == 'MOUSEMOVE':
                self._brush(self.state)
            elif (event.type == 'LEFTMOUSE' and event.value == 'RELEASE') or \
                    (event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS'):
                self._end_stroke("Draw Retopo " + self.state.title())
            return {'RUNNING_MODAL'}

        # IDLE
        if event.type == 'MOUSEMOVE' and self.props.draw_mode == 'RECT':
            self._pick()
        if self.props.draw_mode == 'CONNECT':
            handled = self._connect_idle(event, inside)
            if handled is not None:
                return handled
        if not inside or event.type in _NAV_EVENTS or event.type.startswith('WHEEL') \
                or (event.type == 'LEFTMOUSE' and event.alt):
            return {'PASS_THROUGH'}
        if event.value != 'PRESS':
            return {'RUNNING_MODAL'}
        if event.type in {'ESC', 'RIGHTMOUSE', 'RET', 'NUMPAD_ENTER', 'TAB'}:
            self.finish(context)
            return {'FINISHED'}
        if event.type == 'Z' and event.ctrl and not event.shift:
            self._undo()
        elif event.type in _MODE_KEYS:
            self.props.draw_mode = _MODE_KEYS[event.type]
            self._connect_reset()
        elif event.type == 'LEFT_BRACKET':
            self.props.brush_radius = max(5, int(self.props.brush_radius / 1.15))
        elif event.type == 'RIGHT_BRACKET':
            self.props.brush_radius = min(600, int(self.props.brush_radius * 1.15) + 1)
        elif event.type == 'LEFTMOUSE':
            if event.ctrl or event.shift:
                self.state = 'ERASE' if event.ctrl else 'RELAX'
                self._push_snapshot()
                self.stroke_changed = False
                self._brush(self.state)
            elif self.props.draw_mode == 'RECT':
                self._start_quad()
            elif self.props.draw_mode == 'CONNECT':
                pass   # connect acts on clicks over a border or a hole, handled above
            else:
                self.state = 'PATH'
                self.path2d, self.path3d = [], []
                self.preview = None
                self._add_path_point()
        return {'RUNNING_MODAL'}

    def _modal_quad(self, event, inside):
        q = self.quad
        if self.state == 'DRAG':
            if event.type == 'MOUSEMOVE':
                picked = self._pick()
                if picked is not None:
                    q.set(self.drag, *picked)
                    self._rebuild_quad(auto=False)
            elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                q.commit()
                self.state = 'TWEAK'
                self.drag = None
                self.hover_vert = None
            return {'RUNNING_MODAL'}
        if self.state == 'BEND':
            if event.type == 'MOUSEMOVE':
                k, t, start = self.drag
                target = self._bend_target(start)
                if target is not None:
                    q.pull(k, t, target - start)
                    self._rebuild_quad(auto=False)
            elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                q.commit()
                self.state = 'TWEAK'
                self.drag = None
                self._update_hover()
            return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            if self.state == 'PLACE':
                picked = self._pick()
                if len(q) == 3 and picked is not None:
                    q.add(*picked)
                    self._rebuild_quad(auto=True)
                    q.pop()
                else:
                    self.preview = None
            else:
                self._update_hover()
            return {'PASS_THROUGH'} if not inside else {'RUNNING_MODAL'}

        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'} and self.state == 'TWEAK' \
                and self.hover and self.hover[0] == 'SIDE':
            q.nudge(self.hover[1] % 2, 1 if event.type == 'WHEELUPMOUSE' else -1)
            self._rebuild_quad(auto=False)
            return {'RUNNING_MODAL'}
        if not inside or event.type in _NAV_EVENTS or event.type.startswith('WHEEL') \
                or (event.type == 'LEFTMOUSE' and event.alt):
            return {'PASS_THROUGH'}
        if event.value != 'PRESS':
            return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'}:
            self._reset_quad()
        elif (event.type == 'BACK_SPACE' or (event.type == 'Z' and event.ctrl)) and self.patch is None:
            q.pop()
            self.state = 'PLACE' if len(q) else 'IDLE'
            self.preview = None
            self.hover = None
        elif event.type in {'RET', 'NUMPAD_ENTER', 'SPACE'} and self.state == 'TWEAK':
            self._accept_quad()
        elif event.type == 'LEFTMOUSE':
            if self.state == 'PLACE':
                picked = self._pick()
                if picked is not None:
                    q.add(*picked)
                    if len(q) == 4:
                        self.state = 'TWEAK'
                        self._rebuild_quad(auto=True)
                        self._update_hover()
            elif self.state == 'TWEAK' and self._over_button():
                self._accept_quad()
            elif self.hover and self.hover[0] == 'CORNER':
                self.state = 'DRAG'
                self.drag = self.hover[1]
            elif self.hover and self.hover[0] == 'SIDE':
                self._start_bend()
        return {'RUNNING_MODAL'}

    def _modal_path(self, event):
        if event.type == 'MOUSEMOVE':
            if self._add_path_point():
                self._update_path_preview()
        elif event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            factor = 1 / 1.15 if event.type == 'WHEELUPMOUSE' else 1.15
            if self.props.draw_mode == 'STRIP' and not event.ctrl:
                self.props.strip_width = max(0.0005, self.props.strip_width / factor)
            else:
                self.props.edge_length = max(0.0005, self.props.edge_length * factor)
            self._update_path_preview()
        elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            self.preview = None
            if self.props.draw_mode == 'LASSO':
                self._start_lasso()   # the lasso goes on to its tweak; strips are added right away
            else:
                self._update_path_preview()
                if self.preview is not None:
                    self._commit_grid("Draw Retopo " + _MODE_NAMES[self.props.draw_mode])
                self.state = 'IDLE'
                self.preview = None
            self.path2d, self.path3d = [], []
        elif event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self.state = 'IDLE'
            self.preview = None
            self.path2d, self.path3d = [], []
        return {'RUNNING_MODAL'}

    # --- quad ------------------------------------------------------------

    def _pick(self):
        """Surface point under the mouse, preferring a nearby open-border vertex: (world, vert index) or None."""
        origin, direction = draw_retopo.view_ray(self.region, self.rv3d, self.mouse)
        hit = self.surface.ray_cast(origin, direction)
        bm = bmesh.from_edit_mesh(self.obj.data)
        bm.verts.index_update()
        mw = self.obj.matrix_world
        tol = None if hit is None else hit[2] + max(self.props.edge_length, hit[2] * 0.01)
        best, best_d = None, _PICK_PX
        own = self.patch.verts if self.patch is not None else ()
        for v in bm.verts:
            if not is_open_vert(v) or v.hide or v.index in own:
                continue
            co = mw @ v.co
            s = draw_retopo.to_screen(self.region, self.rv3d, co)
            if s is None:
                continue
            d = (s - self.mouse).length
            if d < best_d and (tol is None or (co - origin).length <= tol):
                best, best_d = (co, v.index), d
        self.hover_vert = best[0] if best else None
        if best:
            return best
        return (hit[0], None) if hit is not None else None

    def _start_quad(self):
        self.quad = QuadBuilder()
        self.preview = None
        self.hover = None
        picked = self._pick()
        if picked is None:
            self.state = 'IDLE'
            return
        self.quad.add(*picked)
        self.state = 'PLACE'

    def _sync_view(self):
        """Generated points project from the current view; done before every build, the view may have moved."""
        p = self.props
        self.surface.set_view(self.rv3d, p.edge_length * 0.5, p.project_angle)
        self.surface.lift = p.lift_curves

    def _rebuild_quad(self, auto):
        """auto: first build of a new quad, projected from the view. Otherwise the built patch is
        bent in place (corner drags, cut changes), settling along its own normals."""
        q = self.quad
        p = self.props
        self.surface.lift = p.lift_curves
        q.refresh_locks(bmesh.from_edit_mesh(self.obj.data), self.obj.matrix_world)
        if not auto and q.base is not None:
            self.preview = q.tweak(self.surface, relax=p.relax_steps, offset=p.offset)
            self.preview_counts = tuple(q.counts)
            if self.patch is not None:
                self.plan = Plan(self.patch, self.preview, q.flip)
            return
        q.auto_counts(p.edge_length)
        self._sync_view()
        centre = sum(q.corners, Vector()) / len(q.corners)
        s = draw_retopo.to_screen(self.region, self.rv3d, centre) or self.mouse
        view_dir = draw_retopo.view_ray(self.region, self.rv3d, s)[1]
        self.preview = q.build(self.surface, view_dir, relax=p.relax_steps, offset=p.offset)
        self.preview_counts = tuple(q.counts)

    def _set_cursor(self, name):
        """Modal cursor: a hand over a draggable corner, a move cursor over a side; None restores it."""
        if name == self._cursor:
            return
        try:
            if name is None:
                self.window.cursor_modal_restore()
            else:
                self.window.cursor_modal_set(name)
        except ReferenceError:
            return
        self._cursor = name

    def _update_hover(self):
        self.hover = self._find_hover()
        kind = self.hover[0] if self.hover else None
        self._set_cursor({'CORNER': 'HAND', 'SIDE': 'SCROLL_XY'}.get(kind))

    def _find_hover(self):
        q = self.quad
        if self._over_button():
            return None
        to2d = lambda co: draw_retopo.to_screen(self.region, self.rv3d, Vector(co))
        for k, co in enumerate(q.corners):
            s = to2d(co)
            if s is not None and (s - self.mouse).length < _PICK_PX:
                return ('CORNER', k)
        if not q.sides:
            return None
        best, hover = _PICK_PX, None
        for k, side in enumerate(q.sides):
            pts = [to2d(p) for p in side]
            for n, (a, b) in enumerate(zip(pts, pts[1:])):
                if a is not None and b is not None:
                    d, t = draw_retopo.seg_dist(self.mouse, a, b)
                    if d < best:
                        best, hover = d, ('SIDE', k)
                        self.hover_at = n + t
        return hover

    def side_point(self, k, at):
        """World point on side k at a fractional vertex index along it."""
        side = self.quad.sides[k]
        n = min(int(at), len(side) - 2)
        return Vector(side[n]).lerp(Vector(side[n + 1]), at - n)

    def _bend_target(self, anchor):
        """Where the mouse pulls a side point: the surface under it, else the view plane through anchor."""
        origin, direction = draw_retopo.view_ray(self.region, self.rv3d, self.mouse)
        hit = self.surface.ray_cast(origin, direction)
        if hit is not None:
            return hit[0]
        return intersect_line_plane(origin, origin + direction, anchor, direction)

    def _start_bend(self):
        q = self.quad
        k = self.hover[1]
        if k in q.locked:
            return
        q.commit()   # bend from the shape as it is now, cut changes included
        anchor = self.side_point(k, self.hover_at)
        start = self._bend_target(anchor) or anchor
        self.drag = (k, min(max(self.hover_at / (len(q.sides[k]) - 1), 0.1), 0.9), start)
        self.state = 'BEND'

    def _accept_quad(self):
        grid = self.preview
        if self.patch is not None:
            if self.state == 'TWEAK' and self.plan is not None:
                me = self.obj.data
                apply_patch(bmesh.from_edit_mesh(me), self.patch, self.plan,
                            self.obj.matrix_world, self.props.weld * self.props.edge_length)
                bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)
                self.exit_with = 'FINISHED'
            self._reset_quad()
            return
        if self.state == 'TWEAK' and grid is not None:
            self._commit_grid("Draw Retopo Quad")
            # The next quad, strip or lasso starts at the density this one ended up with.
            edges = np.concatenate([np.linalg.norm(grid[:, 1:] - grid[:, :-1], axis=2).ravel(),
                                    np.linalg.norm(grid[1:] - grid[:-1], axis=2).ravel()])
            if edges.size:
                self.props.edge_length = max(0.0005, float(edges.mean()))
        self._reset_quad()

    def _reset_quad(self):
        self.quad = QuadBuilder()
        self.state = 'IDLE'
        self.preview = None
        self.hover = None
        self.drag = None
        self._set_cursor(None)
        if self.patch is not None and not self.exit_with:
            self.exit_with = 'CANCELLED'   # patch tweaks end the tool; the faces are left as they were

    # --- strip / lasso ---------------------------------------------------

    def _add_path_point(self):
        """Record the mouse along the stroke; returns True when a new surface point was added."""
        if self.path2d and (self.mouse - self.path2d[-1]).length < 4.0:
            return False
        self.path2d.append(self.mouse.copy())
        hit = self.surface.ray_cast(*draw_retopo.view_ray(self.region, self.rv3d, self.mouse))
        if hit is None:
            return False
        self.path3d.append(hit[0])
        return True

    def _update_path_preview(self):
        self._sync_view()
        p = self.props
        if len(self.path3d) < 2:
            self.preview = None
            return
        mid = self.path2d[len(self.path2d) // 2]
        view_dir = draw_retopo.view_ray(self.region, self.rv3d, mid)[1]
        if p.draw_mode != 'STRIP':
            self.preview = None   # a lasso shows its stroke while drawing and its fill once it's closed
            return
        self.preview = draw_retopo_shapes.strip_grid(self.surface, self.path3d, p.edge_length, p.strip_width,
                                                     view_dir, relax=p.relax_steps, offset=p.offset)
        if self.preview is not None:
            self.preview_counts = (self.preview.shape[1] - 1, self.preview.shape[0] - 1)

    # --- mesh edits ------------------------------------------------------

    def _commit_grid(self, message):
        me = self.obj.data
        bm = bmesh.from_edit_mesh(me)
        self._push_snapshot(bm)
        mw = self.obj.matrix_world
        draw_retopo.add_grid(bm, self.preview, mw.inverted_safe(), self.props.weld * self.props.edge_length, mw)
        bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)
        bpy.ops.ed.undo_push(message=message)

    def _brush(self, mode):
        self._sync_view()
        me = self.obj.data
        bm = bmesh.from_edit_mesh(me)
        mw = self.obj.matrix_world
        mn = mw.to_3x3().inverted_safe().transposed()
        radius = self.props.brush_radius
        r2 = radius * radius
        view_dir = draw_retopo.view_ray(self.region, self.rv3d, self.mouse)[1]

        def in_brush(co, normal):
            s = draw_retopo.to_screen(self.region, self.rv3d, co)
            if s is None:
                return None
            d2 = (s - self.mouse).length_squared
            if d2 > r2 or (mn @ normal).dot(view_dir) > 0.0:
                return None
            return d2 / r2

        if mode == 'ERASE':
            doomed = [f for f in bm.faces if in_brush(mw @ f.calc_center_median(), f.normal) is not None]
            if not doomed:
                return
            bmesh.ops.delete(bm, geom=doomed, context='FACES')
            bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)
        else:
            weights = []
            for v in bm.verts:
                t = in_brush(mw @ v.co, v.normal)
                if t is not None:
                    weights.append((v, self.props.brush_strength * (1.0 - t) ** 2))
            if not weights:
                return
            draw_retopo.relax_verts(bm, weights, self.surface, mw, mw.inverted_safe(), self.props.offset)
            bm.normal_update()
            bmesh.update_edit_mesh(me, loop_triangles=True, destructive=False)
        self.stroke_changed = True

    def _end_stroke(self, message):
        if self.stroke_changed:
            bpy.ops.ed.undo_push(message=message)
        elif self.undo_stack:
            self.undo_stack.pop().free()
        self.state = 'IDLE'
        self.borders = None

    def _push_snapshot(self, bm=None):
        if bm is None:
            bm = bmesh.from_edit_mesh(self.obj.data)
        self.borders = None   # the mesh is about to change; connect re-reads its borders
        self.undo_stack.append(bm.copy())
        if len(self.undo_stack) > _UNDO_LIMIT:
            self.undo_stack.pop(0).free()

    def _undo(self):
        if not self.undo_stack:
            notify.info("Nothing to undo in this Draw Retopo session")
            return
        snap = self.undo_stack.pop()
        self._connect_reset()
        me = self.obj.data
        tmp = bpy.data.meshes.new("_rex_draw_retopo_undo")
        try:
            snap.to_mesh(tmp)
            bm = bmesh.from_edit_mesh(me)
            bm.clear()
            bm.from_mesh(tmp)
            bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)
        finally:
            snap.free()
            bpy.data.meshes.remove(tmp)
        bpy.ops.ed.undo_push(message="Draw Retopo Undo")


class REXTOOLS3_OT_draw_retopo(DrawRetopoModal, Operator):
    """Draw retopology onto the other visible meshes. Click four corners for a quad patch (1), then drag corners,
drag a side to bend it or scroll over it to change its cuts, then press Create; or drag a strip (2), or a lasso (3)
then brush its outline and fill it with quads or rings round a pole; or click borders to bridge them or click
a hole to fill it (4).
Shift+drag relaxes, Ctrl+drag erases"""
    bl_idname = "rextools3.draw_retopo"
    bl_label = "Draw Retopo"
    bl_options = {'REGISTER', 'UNDO'}


def register():
    pass


def unregister():
    pass
