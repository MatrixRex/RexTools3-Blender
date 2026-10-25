"""View Edit (surface): paint the area to change on the mesh with Blender's Texture Paint, onto a mask texture."""
import bpy

from ..core import notify
from ..core import surface_mask
from ..core import view_edit_session as session

_saved_paint = {}


def _paint_settings(context):
    return context.scene.tool_settings.image_paint.unified_paint_settings


class REXTOOLS3_OT_view_edit_surface_mask(bpy.types.Operator):
    """Paint the area to change on the mesh. White paints the mask; press X to swap to black and erase"""
    bl_idname = "rextools3.view_edit_surface_mask"
    bl_label = "Paint Mask on Mesh"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.type == 'MESH' and context.mode in ('OBJECT', 'PAINT_TEXTURE')
                and not session.busy())

    def execute(self, context):
        obj = context.active_object
        if not obj.data.uv_layers:
            notify.error(f"'{obj.name}' has no UV map")
            return {'CANCELLED'}
        props = context.scene.rex_view_edit_props
        fresh = not props.keep_mask and context.mode != 'PAINT_TEXTURE' and session.mask_used(obj)
        mask = surface_mask.ensure_mask(obj, int(props.mask_resolution))
        if fresh:  # the last mask already made an edit: a new edit starts from an empty mask
            surface_mask.reset_mask(mask)
        surface_mask.add_preview(obj, mask)

        if context.mode != 'PAINT_TEXTURE':
            bpy.ops.object.mode_set(mode='TEXTURE_PAINT')
        ip = context.scene.tool_settings.image_paint
        ups = _paint_settings(context)
        if not _saved_paint:
            _saved_paint.update(mode=ip.mode, canvas=ip.canvas, unified=ups.use_unified_color,
                                color=tuple(ups.color), secondary=tuple(ups.secondary_color),
                                occlude=ip.use_occlude, cull=ip.use_backface_culling)
        ip.mode = 'IMAGE'
        ip.canvas = mask
        # only the surface you can see: without these the brush also masks faces hidden inside the mesh
        ip.use_occlude = True
        ip.use_backface_culling = True
        ups.use_unified_color = True
        ups.color = (1.0, 1.0, 1.0)
        ups.secondary_color = (0.0, 0.0, 0.0)

        space = context.space_data
        if space and space.type == 'VIEW_3D' and space.shading.type in ('SOLID', 'WIREFRAME'):
            space.shading.type = 'MATERIAL'
        notify.info("New mask: paint the area in white (X swaps to black to erase)" if fresh else
                    "Paint the area in white (X swaps to black to erase), then press Done or Generate")
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_surface_mask_done(bpy.types.Operator):
    """Stop painting the mask: back to Object Mode, red tint removed (the mask is kept)"""
    bl_idname = "rextools3.view_edit_surface_mask_done"
    bl_label = "Done"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None

    def execute(self, context):
        obj = context.active_object
        if context.mode == 'PAINT_TEXTURE':
            bpy.ops.object.mode_set(mode='OBJECT')
        surface_mask.remove_preview(obj)
        if _saved_paint:
            ip = context.scene.tool_settings.image_paint
            ups = _paint_settings(context)
            ip.mode = _saved_paint["mode"]
            try:
                ip.canvas = _saved_paint["canvas"]
            except Exception:
                pass
            ups.use_unified_color = _saved_paint["unified"]
            ups.color = _saved_paint["color"]
            ups.secondary_color = _saved_paint["secondary"]
            ip.use_occlude = _saved_paint["occlude"]
            ip.use_backface_culling = _saved_paint["cull"]
            _saved_paint.clear()
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_surface_mask_clear(bpy.types.Operator):
    """Delete the active object's surface mask"""
    bl_idname = "rextools3.view_edit_surface_mask_clear"
    bl_label = "Clear Mask"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and surface_mask.get_mask(obj) is not None and context.mode == 'OBJECT'

    def execute(self, context):
        obj = context.active_object
        surface_mask.remove_preview(obj)
        bpy.data.images.remove(surface_mask.get_mask(obj))
        return {'FINISHED'}
