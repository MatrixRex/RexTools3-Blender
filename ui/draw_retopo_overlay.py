"""Draw Retopo viewport overlay: grid previews, quad handles, the Create button and the hint strip.

A mixin for REXTOOLS3_OT_draw_retopo; it reads the operator's state and draws it.
"""
import blf
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from ..core import draw_retopo
from ..core.theme import Theme
from .drawing import draw_rounded_rect, draw_text

PICK_PX = 14.0
MODE_NAMES = {'RECT': "Quad", 'STRIP': "Strip", 'LASSO': "Lasso Fill"}
_BUTTON_SIZE = (180, 42)
_STRIP_HEIGHT = 30
_STRIP_MARGIN = 12

try:
    _shader = gpu.shader.from_builtin('UNIFORM_COLOR')
except Exception:
    _shader = None


def draw(prim, coords, color, size=1.0):
    if _shader is None or not coords:
        return
    gpu.state.blend_set('ALPHA')
    if prim == 'POINTS':
        gpu.state.point_size_set(size)
    else:
        gpu.state.line_width_set(size)
    batch = batch_for_shader(_shader, prim, {"pos": coords})
    _shader.bind()
    _shader.uniform_float("color", color)
    batch.draw(_shader)
    gpu.state.line_width_set(1.0)
    gpu.state.point_size_set(1.0)
    gpu.state.blend_set('NONE')


def segments(pts, closed=False):
    pts = [tuple(p) for p in pts]
    if closed and len(pts) > 2:
        pts.append(pts[0])
    return [p for k in range(len(pts) - 1) for p in (pts[k], pts[k + 1])]


def circle(center, radius, count=48):
    import math
    return segments([(center.x + radius * math.cos(2 * math.pi * k / count),
                       center.y + radius * math.sin(2 * math.pi * k / count)) for k in range(count)], True)



class DrawRetopoOverlay:
    def _button_rect(self):
        """Create button, bottom centre of the viewport: (left, top, width, height) in region pixels."""
        w, h = _BUTTON_SIZE
        return (self.region.width - w) / 2, _STRIP_MARGIN + _STRIP_HEIGHT + 12 + h, w, h

    def _over_button(self):
        x, y, w, h = self._button_rect()
        return x <= self.mouse.x <= x + w and y - h <= self.mouse.y <= y

    def draw_3d(self):
        try:
            grid = self.preview
            if grid is None or self.state not in {'PLACE', 'TWEAK', 'DRAG', 'BEND', 'PATH'}:
                return
            if self.patch is not None and self.plan is not None:
                # The faces Apply will make: triangles where a side's cuts collapse into its old vertices,
                # and the edges of the faces around that stretch to follow.
                gpu.state.depth_test_set('NONE')
                draw('LINES', [tuple(p) for line in self.plan.links for p in line], Theme.COLOR_SUBTEXT, 1.0)
                draw('LINES', [tuple(p) for p in self.plan.edges()], Theme.COLOR_INFO, 1.5)
                draw('LINES', [tuple(p) for p in self.plan.edges(3)], Theme.COLOR_WARNING, 2.0)
                return
            ny, nx = grid.shape[0] - 1, grid.shape[1] - 1
            coords = []
            for j in range(ny + 1):
                coords += segments(grid[j])
            for i in range(nx + 1):
                coords += segments(grid[:, i])
            gpu.state.depth_test_set('NONE')
            draw('LINES', coords, Theme.COLOR_INFO, 1.5)
        except ReferenceError:
            return

    def draw_2d(self):
        try:
            to2d = lambda co: draw_retopo.to_screen(self.region, self.rv3d, Vector(co))
            if self.state in {'PLACE', 'TWEAK', 'DRAG', 'BEND'}:
                self._draw_quad_2d(to2d)
            elif self.state == 'PATH' and len(self.path2d) > 1:
                draw('LINES', segments(self.path2d, self.props.draw_mode == 'LASSO'), Theme.COLOR_SUBTEXT)
            elif self.state in {'RELAX', 'ERASE'} or any(self.mods):
                erase = self.state == 'ERASE' or (self.state == 'IDLE' and self.mods[1])
                color = Theme.COLOR_ERROR if erase else Theme.COLOR_SUCCESS
                draw('LINES', circle(self.mouse, self.props.brush_radius), color, 1.5)
            if self.hover_vert is not None and self.state in {'IDLE', 'PLACE', 'DRAG'} \
                    and self.props.draw_mode == 'RECT':
                s = to2d(self.hover_vert)
                if s is not None:
                    draw('POINTS', [tuple(s)], Theme.COLOR_SUCCESS, 12.0)
            self._draw_hud()
        except ReferenceError:
            return

    def _draw_quad_2d(self, to2d):
        q = self.quad
        corners = [to2d(c) for c in q.corners]
        corners = [c for c in corners if c is not None]
        if self.state == 'PLACE':
            outline = corners + [self.mouse]
            draw('LINES', segments(outline, len(outline) > 2), Theme.COLOR_SUBTEXT)
        elif q.sides:
            for k, side in enumerate(q.sides):
                pts = [p for p in (to2d(c) for c in side) if p is not None]
                if k in q.locked:
                    draw('LINES', segments(pts), Theme.COLOR_SUCCESS, 3.0)
                elif k in q.attached:
                    draw('LINES', segments(pts), Theme.COLOR_SUCCESS, 1.5)
                if self.hover == ('SIDE', k):
                    draw('LINES', segments(pts), Theme.COLOR_WARNING, 3.0)
        if self.state in {'TWEAK', 'BEND'} and self.hover and self.hover[0] == 'SIDE' \
                and self.hover[1] not in q.locked:
            # The bend handle: where a drag grabs the side, or the grabbed point following the mouse.
            k = self.hover[1]
            at = self.drag[1] * (len(q.sides[k]) - 1) if self.state == 'BEND' else self.hover_at
            s = to2d(self.side_point(k, at))
            if s is not None:
                draw('POINTS', [tuple(s)], Theme.COLOR_WARNING, 12.0 if self.state == 'BEND' else 9.0)
        if self.state in {'TWEAK', 'DRAG', 'BEND'}:
            # Grab zones: a faint ring shows how close the mouse must be; the active corner turns orange.
            active = self.drag if self.state == 'DRAG' else (
                self.hover[1] if self.hover and self.hover[0] == 'CORNER' else None)
            for k, c in enumerate(to2d(co) for co in q.corners):
                if c is None:
                    continue
                if k == active:
                    draw('LINES', circle(c, PICK_PX, 32), Theme.COLOR_WARNING, 2.5)
                    draw('POINTS', [tuple(c)], Theme.COLOR_WARNING, 14.0)
                else:
                    draw('LINES', circle(c, PICK_PX, 32), Theme.COLOR_BORDER, 1.0)
                    draw('POINTS', [tuple(c)], Theme.COLOR_TEXT, 9.0)
        else:
            draw('POINTS', [tuple(c) for c in corners], Theme.COLOR_TEXT, 9.0)
        if self.state in {'TWEAK', 'DRAG', 'BEND'}:
            self._draw_button()

    def _draw_button(self):
        x, y, w, h = self._button_rect()
        hot = self.state == 'TWEAK' and self._over_button()
        bg = (0.1, 0.45, 0.2, 0.95) if hot else (0.05, 0.3, 0.12, 0.85)
        draw_rounded_rect(x, y, w, h, bg, Theme.COLOR_SUCCESS, Theme.CORNER_RADIUS)
        label = "Create" if self.patch is None else "Apply"
        blf.size(0, 16)
        tw, th = blf.dimensions(0, label)
        draw_text(label, x + (w - tw) / 2, y - (h + th) / 2, size=16, color=Theme.COLOR_TEXT)

    def _hints(self):
        """Title and (key, action) pairs for the hint strip."""
        p = self.props
        mode = p.draw_mode
        if self.state == 'PLACE':
            return f"Quad: corner {len(self.quad) + 1} of 4", [
                ("LMB", "place corner"), ("Green dot", "snaps to border"),
                ("Backspace", "remove last"), ("Esc", "cancel")]
        if self.state in {'TWEAK', 'DRAG', 'BEND'}:
            q = self.quad
            cuts = " x ".join(f"{n}{' (border)' if q.pair_locked(k) else ''}" for k, n in enumerate(q.counts))
            if self.patch is not None:
                return f"Tweak Patch: {cuts}", [
                    ("Drag corner", "move"), ("Drag side", "bend"), ("Wheel on side", "cuts"),
                    ("Green sides", "neighbours follow"), ("Apply / Enter", "apply"), ("Esc", "cancel")]
            return f"Tweak: {cuts}", [
                ("Drag corner", "move"), ("Drag side", "bend"), ("Wheel on side", "cuts"), ("Create / Enter", "add"),
                ("Backspace", "back"), ("Esc", "discard")]
        if self.state == 'PATH':
            nx, ny = self.preview_counts
            title = f"{MODE_NAMES[mode]}: {nx} x {ny}" if self.preview is not None else MODE_NAMES[mode]
            if mode == 'STRIP':
                return title, [("Wheel", f"width {p.strip_width:.3f}"), ("Ctrl+Wheel", "density"),
                               ("Release", "add"), ("Esc", "cancel")]
            return title, [("Wheel", "density"), ("Release", "add"), ("Esc", "cancel")]
        draw = ("LMB", "click corners") if mode == 'RECT' else ("LMB drag", "draw " + MODE_NAMES[mode].lower())
        return f"Draw Retopo: {MODE_NAMES[mode]}", [
            draw, ("1 2 3", "quad / strip / lasso"), ("Edge", f"{p.edge_length:.3f}"),
            ("Shift / Ctrl drag", "relax / erase"), ("[ ]", f"brush {p.brush_radius}px"),
            ("Ctrl+Z", "undo"), ("Esc", "finish")]

    def _draw_hud(self):
        """One-line hint strip along the bottom centre of the viewport."""
        title, hints = self._hints()
        size, pad, gap = 13, 14, 18
        blf.size(0, size)
        sep = "   "
        parts = [(title, Theme.COLOR_INFO)]
        for key, action in hints:
            parts += [(sep, Theme.COLOR_SUBTEXT), (key + " ", Theme.COLOR_SUCCESS), (action, Theme.COLOR_TEXT)]
        widths = [blf.dimensions(0, text)[0] for text, _c in parts]
        width = sum(widths) + 2 * pad + gap
        if width > self.region.width - 2 * _STRIP_MARGIN:
            size = max(9, int(size * (self.region.width - 2 * _STRIP_MARGIN) / width))
            blf.size(0, size)
            widths = [blf.dimensions(0, text)[0] for text, _c in parts]
            width = sum(widths) + 2 * pad + gap
        x = (self.region.width - width) / 2
        top = _STRIP_MARGIN + _STRIP_HEIGHT
        draw_rounded_rect(x, top, width, _STRIP_HEIGHT, Theme.COLOR_BG, Theme.COLOR_BORDER, Theme.CORNER_RADIUS)
        th = blf.dimensions(0, "Ag")[1]
        tx = x + pad
        ty = _STRIP_MARGIN + (_STRIP_HEIGHT - th) / 2 + 2
        for k, ((text, color), w) in enumerate(zip(parts, widths)):
            draw_text(text, tx, ty, size=size, color=color)
            tx += w + (gap if k == 0 else 0)
