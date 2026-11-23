"""Draw Retopo lasso tweak: after a lasso is drawn, shape its outline with brushes and pick its fill.

A mixin for DrawRetopoModal. LMB drags the outline like a sculpt grab brush,
Shift+LMB smooths it, and in pole fill the centre point can be dragged. Wheel
changes the subdivision, Tab switches between quad and pole fill.
"""
import bmesh
import bpy
from mathutils import Vector

from ..core import draw_retopo
from ..core.draw_retopo_lasso import SHAPE_POINTS, LassoBuilder
from ..core.draw_retopo_shapes import resample
from ..ui.draw_retopo_overlay import PICK_PX

LASSO_STATES = {'LASSO', 'LGRAB', 'LSMOOTH', 'LCENTER'}


class LassoTweakMode:
    def _start_lasso(self):
        """Turn the finished lasso stroke into an outline to tweak."""
        if len(self.path3d) < 3:
            self.state = 'IDLE'
            return
        self.lasso = LassoBuilder(self.path3d, self.props.edge_length, self.props.lasso_fill)
        self.state = 'LASSO'
        self._rebuild_lasso()

    def _rebuild_lasso(self):
        p = self.props
        self._sync_view()
        view_dir = draw_retopo.view_ray(self.region, self.rv3d, self._lasso_screen_centre())[1]
        self.fill = self.lasso.build(self.surface, view_dir, relax=p.relax_steps, offset=p.offset)

    def _lasso_screen_centre(self):
        middle = sum(self.lasso.shape, Vector()) / len(self.lasso.shape)
        return draw_retopo.to_screen(self.region, self.rv3d, middle) or self.mouse

    def lasso_pole_screen(self):
        """Screen position of the pole handle, or None outside pole fill."""
        if self.lasso is None or self.lasso.fill != 'POLE' or self.fill is None:
            return None
        return draw_retopo.to_screen(self.region, self.rv3d, Vector(self.fill.verts[-1]))

    def _end_lasso(self, accept):
        if accept and self.fill is not None:
            me = self.obj.data
            bm = bmesh.from_edit_mesh(me)
            self._push_snapshot(bm)
            mw = self.obj.matrix_world
            draw_retopo.add_fill(bm, self.fill, mw.inverted_safe(), self.props.weld * self.props.edge_length, mw)
            bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)
            bpy.ops.ed.undo_push(message="Draw Retopo Lasso Fill")
            self.props.edge_length = max(0.0005, self.fill.mean_edge())
        self.props.lasso_fill = self.lasso.fill   # the next lasso starts with the fill this one ended on
        self.lasso = None
        self.fill = None
        self.state = 'IDLE'

    def _modal_lasso(self, event, inside):
        lasso = self.lasso
        if self.state in {'LGRAB', 'LSMOOTH', 'LCENTER'}:
            if event.type == 'MOUSEMOVE':
                if self.state == 'LGRAB':
                    self._lasso_grab()
                elif self.state == 'LSMOOTH':
                    self._lasso_smooth()
                else:
                    hit = self.surface.ray_cast(*draw_retopo.view_ray(self.region, self.rv3d, self.mouse))
                    if hit is not None:
                        lasso.centre = hit[0]
                self._rebuild_lasso()
            elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                if self.state != 'LCENTER':
                    lasso.shape = resample(lasso.shape, SHAPE_POINTS, closed=True)   # even out what the brush bunched
                    self._rebuild_lasso()
                self.state = 'LASSO'
                self.lasso_drag = None
            return {'RUNNING_MODAL'}

        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'} and inside and not event.alt                 and (self._on_lasso_edge() or self._over_lasso()):
            step = 1 if event.type == 'WHEELUPMOUSE' else -1
            if self._on_lasso_edge():
                lasso.perimeter(step)
            elif event.ctrl:
                lasso.shift(step)
            elif event.shift:
                lasso.rotate(step)
            else:
                lasso.density(step)
            self._rebuild_lasso()
            return {'RUNNING_MODAL'}
        if not inside or event.type in self.NAV_EVENTS or event.type.startswith('WHEEL') \
                or (event.type == 'LEFTMOUSE' and event.alt):
            return {'PASS_THROUGH'}
        if event.type == 'MOUSEMOVE' or event.value != 'PRESS':
            return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'}:
            self._end_lasso(False)
        elif event.type in {'RET', 'NUMPAD_ENTER', 'SPACE'}:
            self._end_lasso(True)
        elif event.type == 'TAB':
            lasso.toggle()
            self._rebuild_lasso()
        elif event.type == 'LEFT_BRACKET':
            self.props.brush_radius = max(5, int(self.props.brush_radius / 1.15))
        elif event.type == 'RIGHT_BRACKET':
            self.props.brush_radius = min(600, int(self.props.brush_radius * 1.15) + 1)
        elif event.type == 'LEFTMOUSE':
            pole = self.lasso_pole_screen()
            if self._over_button():
                self._end_lasso(True)
            elif pole is not None and (pole - self.mouse).length < PICK_PX:
                self.state = 'LCENTER'
            elif event.shift:
                self.state = 'LSMOOTH'
                self._lasso_smooth()
                self._rebuild_lasso()
            else:
                self._start_grab()
        return {'RUNNING_MODAL'}

    def _on_lasso_edge(self):
        """The mouse is on the fill's outline, where the wheel changes how many vertices go round it."""
        pts = [draw_retopo.to_screen(self.region, self.rv3d, p) for p in self.lasso.outline()]
        pts = [p for p in pts if p is not None]
        return any(draw_retopo.seg_dist(self.mouse, a, b)[0] < PICK_PX for a, b in zip(pts, pts[1:] + pts[:1]))

    def _over_lasso(self):
        """The mouse is inside the outline on screen, where the wheel changes the subdivision instead of zooming."""
        pts = [draw_retopo.to_screen(self.region, self.rv3d, p) for p in self.lasso.shape]
        return draw_retopo.point_in_polygon(self.mouse, [p for p in pts if p is not None])

    # --- outline brushes ---------------------------------------------------

    def _brush_weights(self):
        """(index, screen position, falloff) for the outline points inside the brush."""
        r = float(self.props.brush_radius)
        out = []
        for k, p in enumerate(self.lasso.shape):
            s = draw_retopo.to_screen(self.region, self.rv3d, p)
            if s is None:
                continue
            d = (s - self.mouse).length
            if d < r:
                out.append((k, s, (1.0 - (d / r) ** 2) ** 2))
        return out

    def _start_grab(self):
        self.lasso_drag = (self.mouse.copy(), self._brush_weights())
        self.state = 'LGRAB'

    def _lasso_grab(self):
        """Outline points under the brush follow the mouse by their falloff, landing back on the surface."""
        start, picked = self.lasso_drag
        delta = self.mouse - start
        for k, s, w in picked:
            hit = self.surface.ray_cast(*draw_retopo.view_ray(self.region, self.rv3d, s + delta * w))
            if hit is not None:
                self.lasso.shape[k] = hit[0]

    def _lasso_smooth(self):
        shape = self.lasso.shape
        n = len(shape)
        moved = []
        for k, _s, w in self._brush_weights():
            avg = (shape[k - 1] + shape[(k + 1) % n]) * 0.5
            moved.append((k, shape[k].lerp(avg, 0.5 * w)))
        for k, co in moved:
            shape[k] = draw_retopo.snap(self.surface, co, 0.0)

