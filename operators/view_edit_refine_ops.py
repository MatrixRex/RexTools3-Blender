"""View Edit (refine): pin the good sides of a texture as style views, and clear the pins and locks."""
import bpy

from ..core import notify
from ..core import view_capture
from ..core import view_edit_refine as refine
from ..core import view_edit_session as session
from .view_edit_ops import view_viewport


class REXTOOLS3_OT_view_edit_pin_style(bpy.types.Operator):
    """Keep this view as a style reference for Refine, and lock the surface it sees so no refine repaints it.
    Pin the sides whose texture is already good"""
    bl_idname = "rextools3.view_edit_pin_style"
    bl_label = "Pin Style View"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.type == 'MESH' and context.mode == 'OBJECT' and not session.busy()
                and view_viewport(context) is not None)

    def execute(self, context):
        obj = context.active_object
        if not view_capture.target_images(obj):
            notify.error(f"'{obj.name}' has no image texture on Base Color")
            return {'CANCELLED'}
        try:
            view = refine.viewport_view(*view_viewport(context))
            img = refine.pin_view(context, obj, view)
            share = refine.locked_share(obj)
        except Exception as e:
            notify.error(f"Pin Style View: {e}")
            return {'CANCELLED'}
        notify.success(f"Pinned {img.name}: {share * 100:.0f}% of the surface is locked")
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_clear_style(bpy.types.Operator):
    """Remove the active object's style pins and unlock its whole surface"""
    bl_idname = "rextools3.view_edit_clear_style"
    bl_label = "Clear Pins and Locks"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and not session.busy()
                and (refine.lock_image(obj) is not None or bool(refine.style_images(obj))))

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        n = refine.clear_style(context.active_object)
        notify.info(f"Removed {n} style pin and lock image{'s' if n != 1 else ''}")
        return {'FINISHED'}
