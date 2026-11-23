"""Smart Orbit: orbit the 3D View around a pivot that forgives sloppy aim (see core/smart_orbit.py).

Bound to the middle mouse button in the 3D View, ahead of Blender's own orbit, while the preference is on.
Views Blender locks or handles specially (camera view, lock to object / cursor, quad view sides) are passed
through to Blender's orbit.
"""
import bpy
from bpy.app.handlers import persistent
from bpy.types import Operator
from bpy_extras import view3d_utils
from mathutils import Vector

from ..core import smart_orbit
from ..core.theme import Theme
from ..ui.drawing import draw_crosshair, draw_point

addon_keymaps = []

_MARKER_COLORS = {
    smart_orbit.HIT: Theme.COLOR_INFO,
    smart_orbit.SNAP: Theme.COLOR_SUCCESS,
    smart_orbit.KEPT: Theme.COLOR_WARNING,
}


def _prefs(context):
    try:
        if __package__ and __package__.startswith("bl_ext."):
            addon_name = ".".join(__package__.split(".")[:3])
        else:
            addon_name = __package__.partition('.')[0] if __package__ else "RexTools3"
        return context.preferences.addons[addon_name].preferences
    except Exception:
        return None


class REXTOOLS3_OT_smart_orbit(Operator):
    """Orbit around the surface under the cursor, ignoring far-away surfaces and near misses"""
    bl_idname = "rextools3.smart_orbit"
    bl_label = "Smart Orbit"
    bl_description = ("Orbit around the surface under the cursor. A cursor that slipped onto something far away, "
                      "or off the mesh, keeps the pivot you were working around")
    bl_options = {'GRAB_CURSOR', 'BLOCKING'}

    @classmethod
    def poll(cls, context):
        if context.area is None or context.area.type != 'VIEW_3D' or context.region_data is None:
            return False
        prefs = _prefs(context)
        return prefs is None or prefs.enable_smart_orbit

    def invoke(self, context, event):
        region, rv3d, space = context.region, context.region_data, context.space_data
        if (region.type != 'WINDOW' or rv3d.view_perspective == 'CAMERA' or rv3d.lock_rotation
                or space.lock_object is not None or space.lock_cursor):
            return {'PASS_THROUGH'}

        prefs = _prefs(context)
        scale = context.preferences.system.ui_scale
        radius = (prefs.smart_orbit_radius if prefs else 24) * scale
        tolerance = prefs.smart_orbit_tolerance if prefs else 2.0
        mouse = (event.mouse_region_x, event.mouse_region_y)
        try:
            rays = smart_orbit.ViewRays(context, region, rv3d, space)
            self.pivot, self.kind = smart_orbit.pick_pivot(rays, mouse, radius, tolerance)
        except Exception as e:
            print(f"[RexTools3] Smart Orbit could not pick a pivot, using Blender's orbit: {e}")
            return {'PASS_THROUGH'}

        self.start = (rv3d.view_location.copy(), rv3d.view_rotation.copy(), rv3d.view_distance,
                      rv3d.view_perspective)
        inputs = context.preferences.inputs
        if (rv3d.view_perspective == 'ORTHO' and rv3d.is_orthographic_side_view
                and inputs.use_auto_perspective):
            rv3d.view_perspective = 'PERSP'
        smart_orbit.center_on_depth(rv3d, self.pivot)

        self.region, self.rv3d, self.area = region, rv3d, context.area
        self.button = event.type
        self.last = (event.mouse_x, event.mouse_y)
        self.trackball = inputs.view_rotate_method == 'TRACKBALL'
        # Blender scales its orbit speed down by the UI scale, so a drag turns the same on any display.
        self.sensitivity = (inputs.view_rotate_sensitivity_trackball * 0.007 if self.trackball
                            else inputs.view_rotate_sensitivity_turntable) / scale
        # Like Blender's turntable: seen upside down, left and right swap so the drag still follows the mouse.
        self.reverse = -1.0 if (rv3d.view_rotation @ Vector((0.0, 1.0, 0.0))).z < 0.0 else 1.0
        self.marker_scale = scale
        self.handle = None
        if prefs is None or prefs.smart_orbit_show_pivot:
            self.handle = bpy.types.SpaceView3D.draw_handler_add(self._draw_marker, (), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            dx, dy = event.mouse_x - self.last[0], event.mouse_y - self.last[1]
            self.last = (event.mouse_x, event.mouse_y)
            if dx or dy:
                if self.trackball:
                    rotation = smart_orbit.trackball(self.rv3d, dx, dy, self.sensitivity)
                else:
                    rotation = smart_orbit.turntable(self.rv3d, dx, dy, self.sensitivity, self.reverse)
                smart_orbit.rotate_about(self.rv3d, self.pivot, rotation)
                self.area.tag_redraw()
        elif event.type == self.button and event.value == 'RELEASE':
            smart_orbit.remember(self.rv3d, self.pivot)
            self._finish()
            return {'FINISHED'}
        elif event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            rv3d = self.rv3d
            rv3d.view_location, rv3d.view_rotation, rv3d.view_distance, rv3d.view_perspective = self.start
            self._finish()
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        self._finish()

    def _finish(self):
        if self.handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self.handle, 'WINDOW')
            self.handle = None
        self.area.tag_redraw()

    def _draw_marker(self):
        try:
            context = bpy.context
            if context.region is None or context.region.as_pointer() != self.region.as_pointer():
                return
            xy = view3d_utils.location_3d_to_region_2d(self.region, self.rv3d, self.pivot)
            if xy is None:
                return
            color = _MARKER_COLORS[self.kind]
            s = self.marker_scale
            draw_crosshair(xy, size=5 * s, gap=5 * s, width=1.5 * s, color=color)
            draw_point(xy, radius=2.5 * s, color=color)
        except Exception:
            pass


@persistent
def _forget_on_load(_dummy):
    smart_orbit.forget()


def register():
    if _forget_on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_forget_on_load)

    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:
        prefs = _prefs(bpy.context)
        km = kc.keymaps.get('3D View')
        if not km:
            km = kc.keymaps.new(name='3D View', space_type='VIEW_3D')
        kmi = km.keymap_items.new(REXTOOLS3_OT_smart_orbit.bl_idname, type='MIDDLEMOUSE', value='PRESS')
        kmi.active = bool(prefs.enable_smart_orbit) if prefs else False
        addon_keymaps.append((km, kmi))


def unregister():
    if _forget_on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_forget_on_load)
    smart_orbit.forget()
    for km, kmi in addon_keymaps:
        km.keymap_items.remove(kmi)
    addon_keymaps.clear()
