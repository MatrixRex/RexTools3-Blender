"""AI Texturing: paint a layer's mask on the mesh with Texture Paint (white shows, black hides).

Texture Paint paints the active UV map, the rasteriser and nodes use the render-active one: they are made the
same when painting starts.
"""
import bpy

from ..core import notify
from ..core import ai_tex_layers as lay


def _ups(context):
    return context.scene.tool_settings.image_paint.unified_paint_settings


class REXTOOLS3_OT_ai_tex_paint_mask(bpy.types.Operator):
    """Paint the active layer's mask on the mesh. Black hides the projection, X swaps to white to restore it"""
    bl_idname = "rextools3.ai_tex_paint_mask"
    bl_label = "Paint Mask"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH' or context.mode not in ('OBJECT', 'PAINT_TEXTURE'):
            return False
        layer = lay.active_layer(obj)
        return layer is not None and layer.mask is not None

    def execute(self, context):
        obj = context.active_object
        mask = lay.active_layer(obj).mask
        uvs = obj.data.uv_layers
        if not uvs:
            notify.error(f"'{obj.name}' has no UV map")
            return {'CANCELLED'}
        render_uv = next((l for l in uvs if l.active_render), None)
        if render_uv is not None and uvs.active != render_uv:
            uvs.active = render_uv
        if context.mode != 'PAINT_TEXTURE':
            bpy.ops.object.mode_set(mode='TEXTURE_PAINT')
        ip = context.scene.tool_settings.image_paint
        ups = _ups(context)
        if not lay.PAINT:
            lay.PAINT.update(mode=ip.mode, canvas=ip.canvas, unified=ups.use_unified_color,
                             color=tuple(ups.color), secondary=tuple(ups.secondary_color),
                             occlude=ip.use_occlude, cull=ip.use_backface_culling, shading=None)
        ip.mode = 'IMAGE'
        ip.canvas = mask
        ip.use_occlude = True
        ip.use_backface_culling = True
        ups.use_unified_color = True
        ups.color = (0.0, 0.0, 0.0)
        ups.secondary_color = (1.0, 1.0, 1.0)
        space = context.space_data
        if space and space.type == 'VIEW_3D' and space.shading.type in ('SOLID', 'WIREFRAME'):
            lay.PAINT["shading"] = space.shading.type
            space.shading.type = 'MATERIAL'
        lay.PAINT["on"] = True
        notify.info("Paint black where the projection should hide (X swaps to white to restore)")
        return {'FINISHED'}


class REXTOOLS3_OT_ai_tex_paint_done(bpy.types.Operator):
    """Stop painting the mask and go back to Object Mode"""
    bl_idname = "rextools3.ai_tex_paint_done"
    bl_label = "Done"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None

    def execute(self, context):
        if context.mode == 'PAINT_TEXTURE':
            bpy.ops.object.mode_set(mode='OBJECT')
        if lay.PAINT:
            ip = context.scene.tool_settings.image_paint
            ups = _ups(context)
            ip.mode = lay.PAINT["mode"]
            try:
                ip.canvas = lay.PAINT["canvas"]
            except Exception:
                pass
            ups.use_unified_color = lay.PAINT["unified"]
            ups.color = lay.PAINT["color"]
            ups.secondary_color = lay.PAINT["secondary"]
            ip.use_occlude = lay.PAINT["occlude"]
            ip.use_backface_culling = lay.PAINT["cull"]
            space = context.space_data
            if lay.PAINT.get("shading") and space and space.type == 'VIEW_3D':
                space.shading.type = lay.PAINT["shading"]
            lay.PAINT.clear()
        return {'FINISHED'}


class REXTOOLS3_OT_ai_tex_reset_mask(bpy.types.Operator):
    """Show the whole projection again: fill the active layer's mask with white"""
    bl_idname = "rextools3.ai_tex_reset_mask"
    bl_label = "Reset Mask"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            return False
        layer = lay.active_layer(obj)
        return layer is not None and layer.mask is not None

    def execute(self, context):
        lay.reset_mask(lay.active_layer(context.active_object))
        return {'FINISHED'}
