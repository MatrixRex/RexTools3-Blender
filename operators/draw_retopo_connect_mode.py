"""Draw Retopo connect mode (key 4): bridge open borders or fill gaps and holes.

A mixin for DrawRetopoModal, with two ways to pick (M switches):

Quick: hover shows what a click would do. On a border, the span between its
corners (the wheel grows or shrinks it); inside a hole, its fill (Tab picks quad
or pole first). Click a border, then another, for a bridge; click a hole to fill it.

Rings (closed borders with no patch corners) are picked whole: click an outer
ring and the rings inside it to bridge them, with dividers between inner rings.

Micro: a select brush paints exactly the border edges to use. The first stroke
paints one side, the second the other and opens the preview; Enter after one
stroke fills that run alone (a U, an L, a notch, or a hole when it's a whole loop).

In the preview the wheel inside it refines it, F switches a two-sided pick between
a bridge and a fill, Tab switches quad and pole fill, and Enter or Create adds it.
"""
import bmesh
import bpy
from mathutils.bvhtree import BVHTree

from ..core import draw_retopo, notify
from ..core.draw_retopo_connect import (Bridge, ChainFill, HoleFill, RingConnect, border_loops, edge_runs, is_ring,
                                         span)
from ..ui.draw_retopo_overlay import PICK_PX

CONNECT_STATES = {'CBRIDGE_A', 'CBRIDGE', 'CHOLE', 'CPAINT', 'CRINGS'}


class ConnectMode:
    def _connect_reset(self):
        self.connect_hover = None   # Quick: ('SPAN', loop, edge) or ('HOLE', loop) under the mouse
        self.connect_grow = 0       # Quick: wheel growth of the hovered span
        self.span_a = None          # (loop, vertex indices) of a bridge's sides
        self.span_b = None
        self.bridge = None
        self.hole = None            # (vertex runs, fill builder): what a fill keeps, and the builder
        self.connect_fill = None    # the preview
        self.rings = None           # (outer loop, [inner loops]) and its RingConnect while connecting rings
        self.ring_connect = None
        self.micro = [set(), set()] # Micro: painted (loop, edge) per side
        self.micro_side = 0         # which side the next stroke paints
        self.micro_erase = False
        self.borders = None         # border_loops of the edit mesh, rebuilt after it changes
        if getattr(self, 'state', None) in CONNECT_STATES:
            self.state = 'IDLE'

    # --- the edit mesh's borders ---------------------------------------------

    def _borders(self):
        if self.borders is None:
            bm = bmesh.from_edit_mesh(self.obj.data)
            self.borders_bm = bm   # the loops hold its vertices, which die with the last reference to it
            self.borders = border_loops(bm)
            self.edit_bvh = BVHTree.FromBMesh(bm)
        return self.borders

    def _world(self, v):
        return self.obj.matrix_world @ v.co

    def _span_verts(self, loop, indices):
        verts = self._borders()[loop][0]
        return [verts[k] for k in indices]

    def _span_points(self, loop, indices):
        return [self._world(v) for v in self._span_verts(loop, indices)]

    def _visible(self, co, screen=None):
        """A world point isn't hidden behind the high poly."""
        screen = screen or draw_retopo.to_screen(self.region, self.rv3d, co)
        if screen is None:
            return False
        origin, direction = draw_retopo.view_ray(self.region, self.rv3d, screen)
        hit = self.surface.ray_cast(origin, direction)
        return hit is None or (co - origin).length <= hit[2] + max(self.props.edge_length, hit[2] * 0.01)

    def _occlusion(self):
        """View ray under the mouse and how far along it things can be and still show (None: no limit)."""
        origin, direction = draw_retopo.view_ray(self.region, self.rv3d, self.mouse)
        hit = self.surface.ray_cast(origin, direction)
        tol = None if hit is None else hit[2] + max(self.props.edge_length, hit[2] * 0.01)
        return origin, direction, tol

    def _find_span(self):
        """(loop, edge) of the visible border edge nearest the mouse, within the pick distance."""
        origin, _direction, tol = self._occlusion()
        best, found = PICK_PX, None
        picked = set(self.span_a[1]) if self.span_a and self.state == 'CBRIDGE_A' else set()
        for li, (loop, closed) in enumerate(self._borders()):
            n = len(loop)
            world = [self._world(v) for v in loop]
            pts = [draw_retopo.to_screen(self.region, self.rv3d, co) for co in world]
            for k in range(n if closed else n - 1):
                a, b = pts[k], pts[(k + 1) % n]
                if a is None or b is None:
                    continue
                if picked and li == self.span_a[0] and k in picked and (k + 1) % n in picked:
                    continue   # the side already picked isn't a candidate for the other side
                d, _t = draw_retopo.seg_dist(self.mouse, a, b)
                if d < best and (tol is None or ((world[k] + world[(k + 1) % n]) * 0.5 - origin).length <= tol):
                    best, found = d, (li, k)
        return found

    def _find_hole(self):
        """The smallest closed border round the mouse, when the mouse isn't over the retopo's own faces."""
        origin, direction, tol = self._occlusion()
        borders = self._borders()
        mi = self.obj.matrix_world.inverted_safe()
        loc, _n, _i, _d = self.edit_bvh.ray_cast(mi @ origin, (mi.to_3x3() @ direction).normalized())
        if loc is not None and (tol is None or (self.obj.matrix_world @ loc - origin).length <= tol):
            return None
        nmat = self.obj.matrix_world.to_3x3().inverted_safe().transposed()
        best = None
        for li, (loop, closed) in enumerate(borders):
            if not closed or len(loop) < 3:
                continue
            pts = [draw_retopo.to_screen(self.region, self.rv3d, self._world(v)) for v in loop]
            if any(p is None for p in pts) or not draw_retopo.point_in_polygon(self.mouse, pts):
                continue
            if sum((nmat @ v.normal for v in loop if v.link_faces), direction * 0).dot(direction) > 0.0:
                continue   # the far side of the model (a wire loop has no faces to tell, so it counts as facing)
            area = abs(sum(a.x * b.y - b.x * a.y for a, b in zip(pts, pts[1:] + pts[:1]))) * 0.5
            if best is None or area < best[0]:
                best = (area, li)
        return None if best is None else best[1]

    def _hover_span(self):
        """(loop, vertex indices) the hovered border edge would take, or None."""
        if not self.connect_hover or self.connect_hover[0] != 'SPAN':
            return None
        _kind, li, k = self.connect_hover
        loop, closed = self._borders()[li]
        if is_ring(loop, closed):
            return li, list(range(len(loop)))   # rings are picked whole
        return li, span(loop, closed, k, self.connect_grow)

    def _is_ring(self, li):
        return is_ring(*self._borders()[li])

    def _micro_pick(self):
        return self.props.connect_pick == 'MICRO'

    # --- previews --------------------------------------------------------------

    def _connect_update_hover(self):
        found = self._find_span()
        hover = ('SPAN',) + found if found else None
        if hover is None and self.state == 'IDLE':
            hole = self._find_hole()
            hover = ('HOLE', hole) if hole is not None else None
        old = self.connect_hover
        if hover != old:
            if not hover or not old or hover[:2] != old[:2]:
                self.connect_grow = 0
            self.connect_hover = hover
            self._connect_preview()

    def _connect_preview(self):
        """Quick: rebuild the preview for what's hovered, a hole fill when idle or a bridge once a side is picked."""
        self.connect_fill = None
        hover = self.connect_hover
        if self.state == 'IDLE':
            self.hole = self.ring_connect = self.rings = None
            if hover and hover[0] == 'HOLE':
                inside = self._loops_inside(hover[1])
                if inside and self._make_rings(hover[1], inside):
                    return   # a hole with rings in it connects to them instead of filling over them
                loop = self._borders()[hover[1]][0]
                self.hole = ([loop], HoleFill([self._world(v) for v in loop], self.props.edge_length,
                                              self.props.connect_fill))
                self._build_connect()
        elif self.state == 'CBRIDGE_A':
            self.bridge = None
            self.ring_connect = None
            self.span_b = self._hover_span()
            if not self.span_b or self._overlaps(self.span_a, self.span_b):
                return
            if self._is_ring(self.span_a[0]) and self._is_ring(self.span_b[0]):
                self._make_rings(self.span_a[0], [self.span_b[0]])
            else:
                self._make_bridge()

    def _loops_inside(self, li):
        """The outermost closed borders inside border li on screen: the rings a hole would connect to."""
        borders = self._borders()
        screen = {}
        for k, (loop, closed) in enumerate(borders):
            if closed:
                pts = [draw_retopo.to_screen(self.region, self.rv3d, self._world(v)) for v in loop]
                if all(p is not None for p in pts):
                    screen[k] = pts
        if li not in screen:
            return []
        # Wholly inside, not just by its middle: a ring band's two borders share a middle.
        within = lambda k, o: all(draw_retopo.point_in_polygon(p, screen[o]) for p in screen[k])
        inside = [k for k in screen if k != li and within(k, li)]
        # A ring of faces has two borders; only its outer one meets the hole's fill.
        return [k for k in inside if not any(o != k and within(k, o) for o in inside)]

    def _overlaps(self, a, b):
        return a[0] == b[0] and set(a[1]) & set(b[1])

    def _make_bridge(self, rows=None):
        self.bridge = Bridge(self._span_points(*self.span_a), self._span_points(*self.span_b), self.props.edge_length)
        if rows:
            self.bridge.rows = rows
        self.hole = None
        self._build_connect()

    def _make_rings(self, first, others):
        """Ring connect between picked rings: whichever one holds the others is the outer ring."""
        loops = [first] + [li for li in others if li != first]
        world = {li: [self._world(v) for v in self._borders()[li][0]] for li in loops}
        for outer in loops:
            inners = [li for li in loops if li != outer]
            if not inners:
                break
            rc = RingConnect(self.surface, world[outer], [world[li] for li in inners], self.props.edge_length)
            if rc.valid:
                if self.ring_connect is not None:
                    rc.extra_rows = self.ring_connect.extra_rows
                self.rings, self.ring_connect = (outer, inners), rc
                self.hole = self.bridge = None
                self._build_connect()
                return True
        return False

    def _toggle_ring(self, li):
        """While connecting rings: a click on a ring adds it, or takes it out again."""
        outer, inners = self.rings
        if li == outer:
            return
        inners = [x for x in inners if x != li] if li in inners else inners + [li]
        if inners:
            self._make_rings(outer, inners)

    def _make_side_fill(self):
        """The area between a bridge's two sides, closed at both ends, as a fill instead of a strip."""
        a = self._span_verts(*self.span_a)
        b = self._span_verts(*self.span_b)
        b = b if self.bridge.b_reversed else b[::-1]   # round the outline: back from a's end to its start
        self.hole = ([a, b], ChainFill(self.surface, [[self._world(v) for v in a], [self._world(v) for v in b]],
                                       self.props.edge_length, self.props.connect_fill))
        self._build_connect()

    def _build_connect(self):
        p = self.props
        self._sync_view()
        view_dir = draw_retopo.view_ray(self.region, self.rv3d, self.mouse)[1]
        if self.ring_connect is not None:
            self.connect_fill = self.ring_connect.build(view_dir, offset=p.offset)
        elif self.hole is not None:
            self.connect_fill = self.hole[1].build(self.surface, view_dir, relax=p.relax_steps, offset=p.offset)
        elif self.bridge is not None:
            self.connect_fill = self.bridge.build(self.surface, view_dir, offset=p.offset)

    def _over_connect(self):
        """The mouse is over the preview's outline on screen, where the wheel refines it."""
        if self.ring_connect is not None:
            outline = self.ring_connect.outer
        elif self.hole is not None:
            outline = self.hole[1].points
        elif self.bridge is not None:
            outline = self.bridge.a + self.bridge.b[::-1]
        else:
            return False
        pts = [draw_retopo.to_screen(self.region, self.rv3d, co) for co in outline]
        return draw_retopo.point_in_polygon(self.mouse, [p for p in pts if p is not None])

    # --- micro pick ------------------------------------------------------------

    def _micro_paint(self):
        """Add (or with Ctrl, remove) the visible border edges under the brush to the side being painted."""
        r = float(self.props.brush_radius)
        side = self.micro[self.micro_side]
        for li, (loop, closed) in enumerate(self._borders()):
            n = len(loop)
            for k in range(n if closed else n - 1):
                mid = (self._world(loop[k]) + self._world(loop[(k + 1) % n])) * 0.5
                s = draw_retopo.to_screen(self.region, self.rv3d, mid)
                if s is None or (s - self.mouse).length > r or not self._visible(mid, s):
                    continue
                if self.micro_erase:
                    for group in self.micro:
                        group.discard((li, k))
                elif (li, k) not in self.micro[1 - self.micro_side]:
                    side.add((li, k))

    def _micro_run(self, group):
        """The longest run of painted edges in a side: (loop, vertex indices, whole loop) or None."""
        best = None
        for li in {li for li, _k in group}:
            loop, closed = self._borders()[li]
            for verts, whole in edge_runs(len(loop), closed, [k for l, k in group if l == li]):
                if best is None or len(verts) > len(best[1]):
                    best = (li, verts, whole)
        return best

    def _micro_rings(self, group):
        """Rings painted all the way round in a side."""
        out = []
        for li in {li for li, _k in group}:
            loop, closed = self._borders()[li]
            if is_ring(loop, closed) and sum(1 for l, _k in group if l == li) >= len(loop):
                out.append(li)
        return out

    def _micro_resolve(self):
        """Open the preview for what's painted: a bridge for two sides, a fill for one."""
        a, b = self._micro_run(self.micro[0]), self._micro_run(self.micro[1])
        if a is None:
            return
        rings_b = self._micro_rings(self.micro[1])
        if a[2] and self._is_ring(a[0]) and rings_b and self._make_rings(a[0], rings_b):
            self.state = 'CRINGS'
            return
        if b is not None:
            self.span_a, self.span_b = a[:2], b[:2]
            self._make_bridge()
            self.state = 'CBRIDGE'
            return
        verts = self._span_verts(a[0], a[1])
        if a[2]:
            builder = HoleFill([self._world(v) for v in verts], self.props.edge_length, self.props.connect_fill)
        elif len(verts) < 3:
            notify.info("Paint at least two border edges to fill, or paint a second side to bridge")
            return
        else:
            builder = ChainFill(self.surface, [[self._world(v) for v in verts]], self.props.edge_length,
                                self.props.connect_fill)
        self.span_a = self.span_b = None
        self.bridge = None
        self.hole = ([verts], builder)
        self._build_connect()
        self.state = 'CHOLE'

    # --- events ----------------------------------------------------------------

    def _connect_idle(self, event, inside):
        """Connect mode's part of the idle state; None leaves the event to the shared idle keys."""
        if event.type == 'M' and event.value == 'PRESS':
            self.props.connect_pick = 'QUICK' if self._micro_pick() else 'MICRO'
            self._connect_reset()
            return {'RUNNING_MODAL'}
        if event.type == 'TAB' and event.value == 'PRESS':
            self.props.connect_fill = 'POLE' if self.props.connect_fill == 'QUAD' else 'QUAD'
            if self.hole is not None:
                self.hole[1].toggle()
                self._build_connect()
            return {'RUNNING_MODAL'}
        if self._micro_pick():
            return self._micro_idle(event, inside)

        if event.type == 'MOUSEMOVE':
            if inside:
                self._connect_update_hover()
            return None
        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'} and inside and self._hover_span() \
                and not (event.ctrl or event.alt):
            self.connect_grow += 1 if event.type == 'WHEELUPMOUSE' else -1
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS' and inside \
                and not (event.shift or event.ctrl or event.alt) and self.connect_hover:
            if self.connect_hover[0] == 'SPAN':
                self.span_a = self._hover_span()
                self.connect_hover = None
                self.state = 'CBRIDGE_A'
            elif self.ring_connect is not None:
                self.state = 'CRINGS'
                self.connect_hover = None
            elif self.hole is not None:
                self.state = 'CHOLE'
            return {'RUNNING_MODAL'}
        return None

    def _micro_idle(self, event, inside):
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS' and inside and not (event.shift or event.alt):
            self.micro_erase = event.ctrl
            self.state = 'CPAINT'
            self._micro_paint()
            return {'RUNNING_MODAL'}
        if event.value != 'PRESS':
            return None
        if event.type in {'RET', 'NUMPAD_ENTER', 'SPACE'}:
            self._micro_resolve()
            return {'RUNNING_MODAL'}
        if event.type in {'ESC', 'BACK_SPACE'} and (self.micro[0] or self.micro[1]):
            # Clear the side painted last, then the first; Esc with nothing painted finishes the tool.
            if self.micro[1]:
                self.micro[1].clear()
            else:
                self.micro[0].clear()
            self.micro_side = 1 if self.micro[0] else 0
            return {'RUNNING_MODAL'}
        return None

    def _modal_connect(self, event, inside):
        if self.state == 'CPAINT':
            if event.type == 'MOUSEMOVE':
                self._micro_paint()
            elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self.state = 'IDLE'
                if not self.micro_erase and self.micro[self.micro_side]:
                    if self.micro_side == 0:
                        self.micro_side = 1          # the next stroke paints the other side
                    else:
                        self._micro_resolve()        # both sides painted: show the bridge
            return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            if self.state == 'CRINGS' and inside:
                found = self._find_span()
                self.connect_hover = ('SPAN',) + found if found and self._is_ring(found[0]) else None
            elif self.state == 'CBRIDGE_A' and inside:
                self._connect_update_hover()
            return {'RUNNING_MODAL'} if inside else {'PASS_THROUGH'}

        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'} and inside and not event.alt:
            step = 1 if event.type == 'WHEELUPMOUSE' else -1
            if self.state == 'CBRIDGE_A' and self._hover_span() and not event.ctrl:
                self.connect_grow += step
                self._connect_preview()
                return {'RUNNING_MODAL'}
            if self.state == 'CRINGS' and self._over_connect() and not (event.ctrl or event.shift):
                self.ring_connect.density(step)
                self._build_connect()
                return {'RUNNING_MODAL'}
            if self.state in {'CBRIDGE', 'CHOLE'} and self._over_connect():
                if self.state == 'CBRIDGE':
                    if event.ctrl:
                        return {'PASS_THROUGH'}
                    if event.shift:
                        self._slide_b(step)
                    else:
                        self.bridge.density(step)
                elif event.ctrl:
                    self.hole[1].shift(step)
                elif event.shift:
                    self.hole[1].rotate(step)
                else:
                    self.hole[1].density(step)
                self._build_connect()
                return {'RUNNING_MODAL'}
        if not inside or event.type in self.NAV_EVENTS or event.type.startswith('WHEEL') \
                or (event.type == 'LEFTMOUSE' and event.alt):
            return {'PASS_THROUGH'}
        if event.value != 'PRESS':
            return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE', 'BACK_SPACE'}:
            self._connect_back()
        elif event.type in {'RET', 'NUMPAD_ENTER', 'SPACE'} and self.state in {'CBRIDGE', 'CHOLE', 'CRINGS'}:
            self._connect_commit()
        elif event.type == 'TAB' and self.state == 'CHOLE':
            self.hole[1].toggle()
            self.props.connect_fill = self.hole[1].fill
            self._build_connect()
        elif event.type == 'F' and self.span_b is not None and self.state in {'CBRIDGE', 'CHOLE'}:
            # A two-sided pick: switch between a strip of rows and a fill of the area between the sides.
            if self.state == 'CBRIDGE':
                self._make_side_fill()
                self.state = 'CHOLE'
            else:
                self._make_bridge(self.bridge.rows if self.bridge else None)
                self.state = 'CBRIDGE'
        elif event.type == 'LEFTMOUSE':
            if self.state in {'CBRIDGE', 'CHOLE', 'CRINGS'} and self._over_button():
                self._connect_commit()
            elif self.state == 'CRINGS' and self.connect_hover:
                self._toggle_ring(self.connect_hover[1])
            elif self.state == 'CBRIDGE_A' and self.ring_connect is not None:
                self.state = 'CRINGS'
                self.connect_hover = None
            elif self.state == 'CBRIDGE_A' and self.bridge is not None:
                self.state = 'CBRIDGE'
        return {'RUNNING_MODAL'}

    def _connect_back(self):
        """Esc steps back. Quick: bridge preview -> second side -> nothing. Micro: preview -> the painted sides."""
        if self._micro_pick():
            self.state = 'IDLE'
            self.hole = self.bridge = self.connect_fill = self.ring_connect = self.rings = None
            self.span_a = self.span_b = None
        elif self.state in {'CBRIDGE', 'CRINGS'} or (self.state == 'CHOLE' and self.span_b is not None):
            self.state = 'CBRIDGE_A'
            self.hole = self.ring_connect = self.rings = None
            self.connect_hover = None
            self._connect_update_hover()
        else:
            self._connect_reset()

    def _slide_b(self, step):
        """Shift+wheel on a bridge: move the second side one vertex along its border."""
        li, idx = self.span_b
        loop, closed = self._borders()[li]
        n = len(loop)
        moved = [k + step for k in idx]
        if not closed and (min(moved) < 0 or max(moved) >= n):
            return
        moved = [k % n for k in moved]
        if self._overlaps(self.span_a, (li, moved)):
            return
        self.span_b = (li, moved)
        self._make_bridge(self.bridge.rows)

    def _connect_commit(self):
        fill = self.connect_fill
        if fill is None:
            return
        me = self.obj.data
        bm = bmesh.from_edit_mesh(me)
        if self.ring_connect is not None:
            borders = self._borders()
            outer, inners = self.rings
            keep = {k: borders[outer][0][o[1]] if o[0] == 'o' else borders[inners[o[1]]][0][o[2]]
                    for k, o in fill.ref.items()}
            message = "Draw Retopo Connect Rings"
        elif self.hole is not None:
            runs, builder = self.hole
            keep = {}
            for k, o in fill.ref.items():
                owner = builder.owner(o)
                if owner is not None:
                    keep[k] = runs[owner[0]][owner[1]]
            self.props.connect_fill = builder.fill
            message = "Draw Retopo Fill"
        else:
            a = self._span_verts(*self.span_a)
            b = self._span_verts(*self.span_b)
            if self.bridge.b_reversed:
                b = b[::-1]
            keep = {k: (a if side == 'a' else b)[i] for k, (side, i) in fill.ref.items()}
            message = "Draw Retopo Bridge"
        self._push_snapshot(bm)
        mw = self.obj.matrix_world
        draw_retopo.add_fill(bm, fill, mw.inverted_safe(), self.props.weld * self.props.edge_length, mw, keep)
        bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)
        bpy.ops.ed.undo_push(message=message)
        self._connect_reset()

    # --- drawing helpers -------------------------------------------------------

    def connect_spans(self):
        """World polylines to highlight: (points, kind), kind 'A' or 'B' for picked sides, 'HOVER' for the hovered."""
        out = []
        if self.state == 'CRINGS':
            borders = self._borders()
            outer, inners = self.rings
            ring = lambda li: [self._world(v) for v in borders[li][0] + borders[li][0][:1]]
            out = [(ring(outer), 'A')] + [(ring(li), 'B') for li in inners]
            if self.connect_hover and self.connect_hover[1] != outer:
                out.append((ring(self.connect_hover[1]), 'HOVER'))
            return out
        if self.state == 'CHOLE' and self.span_b is None:
            return out
        if self._micro_pick() and self.state in {'IDLE', 'CPAINT'}:
            for kind, group in zip(('A', 'B'), self.micro):
                for li, k in group:
                    loop = self._borders()[li][0]
                    out.append(([self._world(loop[k]), self._world(loop[(k + 1) % len(loop)])], kind))
            return out
        if self.span_a:
            out.append((self._span_points(*self.span_a), 'A'))
        if self.span_b and self.state in {'CBRIDGE', 'CHOLE'}:
            out.append((self._span_points(*self.span_b), 'B'))
        hovered = self._hover_span() if self.state in {'IDLE', 'CBRIDGE_A'} else None
        if hovered:
            out.append((self._span_points(*hovered), 'HOVER'))
        return out
