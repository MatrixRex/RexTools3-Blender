"""View Edit: paint the area to change straight on the 3D viewport, then capture the view."""
import numpy as np
import bpy
import gpu
from gpu_extras.batch import batch_for_shader

from ..core import notify
from ..core import view_capture
from ..core import view_edit_session

OVERLAY_IMAGE = "ViewEdit_MaskOverlay"
NAV_EVENTS = {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM', 'NDOF_MOTION',
              'NUMPAD_1', 'NUMPAD_2', 'NUMPAD_3', 'NUMPAD_4', 'NUMPAD_5', 'NUMPAD_6', 'NUMPAD_7', 'NUMPAD_8',
              'NUMPAD_9', 'NUMPAD_PERIOD', 'NUMPAD_PLUS', 'NUMPAD_MINUS'}
HEADER = ("View Edit mask:  LMB paint  |  Ctrl+LMB erase  |  [ ] or Ctrl+Wheel brush size  |  "
          "Enter capture  |  Esc cancel  |  Navigate before painting")


class REXTOOLS3_OT_view_edit_paint_mask(bpy.types.Operator):
    """Paint the area to repaint on the active object, from the current view. Enter captures the view"""
    bl_idname = "rextools3.view_edit_paint_mask"
    bl_label = "Paint Mask"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (context.area is not None and context.area.type == 'VIEW_3D' and obj is not None
                and obj.type == 'MESH' and context.mode == 'OBJECT' and not view_edit_session.busy())

    # -- drawing ----------------------------------------------------------------

    def _draw(self):
        if bpy.context.region != self.region:
            return
        gpu.state.blend_set('ALPHA')
        tex = gpu.texture.from_image(self.overlay)
        w, h = self.size
        shader = gpu.shader.from_builtin('IMAGE_COLOR')
        batch = batch_for_shader(shader, 'TRI_FAN', {
            "pos": [(0, 0), (w, 0), (w, h), (0, h)],
            "texCoord": [(0, 0), (1, 0), (1, 1), (0, 1)],
        })
        shader.bind()
        shader.uniform_sampler("image", tex)
        shader.uniform_float("color", (1, 1, 1, 1))
        batch.draw(shader)

        mx, my = self.mouse
        r = self.radius
        ang = np.linspace(0, 2 * np.pi, 48, endpoint=False)
        pts = [(mx + r * np.cos(a), my + r * np.sin(a)) for a in ang]
        line = gpu.shader.from_builtin('UNIFORM_COLOR')
        circle = batch_for_shader(line, 'LINE_LOOP', {"pos": pts})
        line.bind()
        line.uniform_float("color", (0.4, 0.8, 1.0, 0.9) if self.erase_hint else (1.0, 0.35, 0.3, 0.9))
        circle.draw(line)
        gpu.state.blend_set('NONE')

    def _refresh_overlay(self):
        m = self.mask[::2, ::2]
        rgba = np.empty(m.shape + (4,), np.float32)
        rgba[..., 0] = 1.0
        rgba[..., 1] = 0.25
        rgba[..., 2] = 0.2
        rgba[..., 3] = m * 0.45
        self.overlay.pixels.foreach_set(rgba.ravel())
        self.overlay.update()

    # -- painting ---------------------------------------------------------------

    def _stamp(self, x, y, erase):
        r = self.radius
        h, w = self.mask.shape
        x0, x1 = max(int(x - r), 0), min(int(x + r) + 1, w)
        y0, y1 = max(int(y - r), 0), min(int(y + r) + 1, h)
        if x0 >= x1 or y0 >= y1:
            return
        ys, xs = np.mgrid[y0:y1, x0:x1]
        d = np.hypot(xs + 0.5 - x, ys + 0.5 - y) / r
        v = np.clip((1.0 - d) / 0.3, 0.0, 1.0)
        v = v * v * (3 - 2 * v)
        sub = self.mask[y0:y1, x0:x1]
        if erase:
            np.minimum(sub, 1.0 - v, out=sub)
        else:
            np.maximum(sub, v, out=sub)

    def _stroke_to(self, x, y, erase):
        lx, ly = self.last
        steps = max(1, int(np.hypot(x - lx, y - ly) / max(1.0, self.radius * 0.3)))
        for i in range(1, steps + 1):
            t = i / steps
            self._stamp(lx + (x - lx) * t, ly + (y - ly) * t, erase)
        self.last = (x, y)

    # -- modal ------------------------------------------------------------------

    def invoke(self, context, event):
        self.area = context.area
        self.region = next((r for r in context.area.regions if r.type == 'WINDOW'), None)
        if self.region is None:
            return {'CANCELLED'}
        obj = context.active_object
        if not view_capture.target_images(obj):
            notify.error(f"'{obj.name}' has no image texture on Base Color")
            return {'CANCELLED'}
        self.props = context.scene.rex_view_edit_props
        self.size = (self.region.width, self.region.height)
        self.mask = np.zeros((self.size[1], self.size[0]), np.float32)
        self.radius = float(self.props.brush_size)
        self.mouse = (event.mouse_region_x, event.mouse_region_y)
        self.last = self.mouse
        self.painting = False
        self.erase = False
        self.erase_hint = False

        oh, ow = self.mask[::2, ::2].shape
        img = bpy.data.images.get(OVERLAY_IMAGE)
        if img is not None and tuple(img.size) != (ow, oh):
            bpy.data.images.remove(img)
            img = None
        self.overlay = img or bpy.data.images.new(OVERLAY_IMAGE, ow, oh, alpha=True)
        self.overlay.alpha_mode = 'STRAIGHT'
        self._refresh_overlay()

        self.handle = bpy.types.SpaceView3D.draw_handler_add(self._draw, (), 'WINDOW', 'POST_PIXEL')
        context.area.header_text_set(HEADER)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _finish(self, context):
        bpy.types.SpaceView3D.draw_handler_remove(self.handle, 'WINDOW')
        self.area.header_text_set(None)
        img = bpy.data.images.get(OVERLAY_IMAGE)
        if img is not None:
            bpy.data.images.remove(img)
        self.area.tag_redraw()

    def modal(self, context, event):
        if (self.region.width, self.region.height) != self.size:
            self._finish(context)
            notify.warning("The viewport was resized: paint the mask again")
            return {'CANCELLED'}

        self.erase_hint = event.ctrl
        if event.type == 'MOUSEMOVE':
            self.mouse = (event.mouse_region_x, event.mouse_region_y)
            if self.painting:
                self._stroke_to(*self.mouse, self.erase)
                self._refresh_overlay()
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE':
            if event.value == 'PRESS':
                self.painting, self.erase = True, event.ctrl
                self.last = (event.mouse_region_x, event.mouse_region_y)
                self._stamp(*self.last, self.erase)
                self._refresh_overlay()
            elif event.value == 'RELEASE':
                self.painting = False
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}

        grow = {'RIGHT_BRACKET': 1.15, 'LEFT_BRACKET': 1 / 1.15}.get(event.type)
        if event.ctrl and event.type in ('WHEELUPMOUSE', 'WHEELDOWNMOUSE'):
            grow = 1.1 if event.type == 'WHEELUPMOUSE' else 1 / 1.1
        if grow and event.value == 'PRESS':
            self.radius = float(np.clip(self.radius * grow, 4, 600))
            self.props.brush_size = int(self.radius)
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type in ('RET', 'NUMPAD_ENTER', 'SPACE') and event.value == 'PRESS':
            if self.mask.max() < 0.05:
                notify.warning("Paint the area to change first")
                return {'RUNNING_MODAL'}
            self._finish(context)
            space = self.area.spaces.active
            try:
                view_edit_session.capture(context, context.active_object, self.region, space.region_3d, space,
                                          self.mask, self.props.isolate)
            except Exception as e:
                notify.error(f"Capture failed: {e}")
                return {'CANCELLED'}
            notify.success("View captured. Write a prompt and press Generate")
            return {'FINISHED'}

        if event.type in ('ESC', 'RIGHTMOUSE') and event.value == 'PRESS':
            self._finish(context)
            return {'CANCELLED'}

        if event.type in NAV_EVENTS:
            # The mask belongs to this exact view: navigation only before the first stroke.
            if self.mask.max() == 0:
                return {'PASS_THROUGH'}
            return {'RUNNING_MODAL'}

        return {'RUNNING_MODAL'}
