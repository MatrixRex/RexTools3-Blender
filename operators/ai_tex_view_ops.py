"""AI Texturing: look through a layer's camera (square render) and go back, plus an optional viewport frame
showing the square the next generation captures."""
import bpy
import gpu
from gpu_extras.batch import batch_for_shader

from ..core import notify
from ..core.theme import Theme

_SAVED = {}  # area pointer -> saved view / scene state
_SCENE_KEY = "rex_ai_tex_saved_res"
_handle = {}


def _view_area(context):
    area = context.area
    if area is None or area.type != 'VIEW_3D':
        return None, None, None
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    return area, region, area.spaces.active.region_3d


class REXTOOLS3_OT_ai_tex_view_layer(bpy.types.Operator):
    """Look through this layer's camera"""
    bl_idname = "rextools3.ai_tex_view_layer"
    bl_label = "View Through Camera"
    bl_options = {'REGISTER'}

    index: bpy.props.IntProperty(default=-1, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D' and context.active_object is not None

    def execute(self, context):
        obj = context.active_object
        layers = obj.rex_ai_tex.layers
        i = self.index if self.index >= 0 else obj.rex_ai_tex.active_index
        if not (0 <= i < len(layers)) or layers[i].camera is None:
            notify.error("This layer has no camera")
            return {'CANCELLED'}
        cam = layers[i].camera
        area, region, rv3d = _view_area(context)
        if rv3d is None or region is None:
            return {'CANCELLED'}
        scene, render = context.scene, context.scene.render
        key = area.as_pointer()
        if key not in _SAVED:
            _SAVED[key] = dict(camera=scene.camera, res=(render.resolution_x, render.resolution_y),
                               aspect=(render.pixel_aspect_x, render.pixel_aspect_y),
                               persp=rv3d.view_perspective, loc=rv3d.view_location.copy(),
                               rot=rv3d.view_rotation.copy(), dist=rv3d.view_distance)
        if _SCENE_KEY not in scene:
            scene[_SCENE_KEY] = [render.resolution_x, render.resolution_y, render.pixel_aspect_x,
                                 render.pixel_aspect_y]
        render.resolution_y = render.resolution_x
        render.pixel_aspect_x = render.pixel_aspect_y = 1.0
        from ..core import ai_tex_capture
        ai_tex_capture.hide_camera(cam)  # also covers cameras made before they were hidden
        scene.camera = cam
        rv3d.view_perspective = 'CAMERA'
        with context.temp_override(area=area, region=region):
            bpy.ops.view3d.view_center_camera()
        return {'FINISHED'}


class REXTOOLS3_OT_ai_tex_view_restore(bpy.types.Operator):
    """Go back to the view and render settings from before looking through a layer camera"""
    bl_idname = "rextools3.ai_tex_view_restore"
    bl_label = "Back to Previous View"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return context.scene.get(_SCENE_KEY) is not None

    def execute(self, context):
        scene, render = context.scene, context.scene.render
        area, _, rv3d = _view_area(context)
        saved = _SAVED.pop(area.as_pointer(), None) if area is not None else None
        if saved is not None:
            scene.camera = saved["camera"]
            render.resolution_x, render.resolution_y = saved["res"]
            render.pixel_aspect_x, render.pixel_aspect_y = saved["aspect"]
            rv3d.view_perspective = saved["persp"]
            rv3d.view_location = saved["loc"]
            rv3d.view_rotation = saved["rot"]
            rv3d.view_distance = saved["dist"]
        else:  # after a reload or in another area: only the resolution survives
            rx, ry, ax, ay = scene[_SCENE_KEY]
            render.resolution_x, render.resolution_y = int(rx), int(ry)
            render.pixel_aspect_x, render.pixel_aspect_y = ax, ay
        if not _SAVED:
            del scene[_SCENE_KEY]
        return {'FINISHED'}


def _draw_frame():
    context = bpy.context
    s = getattr(context.scene, "rex_ai_tex_settings", None)
    region = context.region
    if s is None or not s.show_frame or region is None or region.type != 'WINDOW':
        return
    w, h = region.width, region.height
    side = min(w, h)
    x0, y0 = (w - side) / 2, (h - side) / 2
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'LINE_LOOP', {
        "pos": [(x0, y0), (x0 + side, y0), (x0 + side, y0 + side), (x0, y0 + side)]})
    gpu.state.blend_set('ALPHA')
    shader.bind()
    shader.uniform_float("color", Theme.COLOR_INFO)
    batch.draw(shader)
    gpu.state.blend_set('NONE')


def register():
    if not bpy.app.background and "h" not in _handle:
        _handle["h"] = bpy.types.SpaceView3D.draw_handler_add(_draw_frame, (), 'WINDOW', 'POST_PIXEL')


def unregister():
    h = _handle.pop("h", None)
    if h is not None:
        bpy.types.SpaceView3D.draw_handler_remove(h, 'WINDOW')
