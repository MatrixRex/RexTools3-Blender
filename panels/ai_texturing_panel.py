"""AI Texturing panel (own sidebar tab): projection layers, generate from the viewport, projection settings,
bake."""
import time

import bpy
from bpy.types import Panel, UIList

from ..core import ai_tex_job
from ..core import ai_tex_layers as lay
from ..ui.utils import draw_section, draw_call_to_action


class REXTOOLS3_UL_ai_tex_layers(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        if item.uid in ai_tex_job.JOBS:
            status = 'TIME'
        elif item.status in ('FAILED', 'EMPTY'):  # EMPTY with no job: the request was lost (reload, restart)
            status = 'ERROR'
        else:
            status = 'IMAGE_DATA'
        row.label(text="", icon=status)
        row.prop(item, "name", text="", emboss=False)
        row.prop(item, "visible", text="", icon='HIDE_OFF' if item.visible else 'HIDE_ON', emboss=False)
        op = row.operator("rextools3.ai_tex_view_layer", text="", icon='VIEW_CAMERA', emboss=False)
        op.index = index


class REXTOOLS3_PT_ai_texturing(Panel):
    bl_label = "AI Texturing"
    bl_idname = "VIEW3D_PT_rextools3_ai_texturing"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "AI Texturing"

    @classmethod
    def poll(cls, context):
        return getattr(context.scene, "rex_ai_tex_settings", None) is not None

    def draw_header(self, context):
        self.layout.label(icon='TEXTURE')

    @staticmethod
    def _draw_running(layout, obj):
        """A live line per running request (read-only: the poll timer redraws the panel every second)."""
        for uid, job in ai_tex_job.JOBS.items():
            if job["obj"] != obj.name:
                continue
            found = lay.find(uid)
            name = found[1].name if found else "layer"
            box = layout.box()
            box.label(text=f"Generating {name}... {int(time.time() - job['started'])} s", icon='TIME')

    def _draw_layers(self, context, layout, obj):
        col = draw_section(layout, "Projection Layers", icon='RENDERLAYERS')
        if obj is None or obj.type != 'MESH':
            col.label(text="Select a mesh object", icon='INFO')
            return
        ai = obj.rex_ai_tex
        row = col.row()
        row.template_list("REXTOOLS3_UL_ai_tex_layers", "", ai, "layers", ai, "active_index", rows=4)
        side = row.column(align=True)
        side.operator("rextools3.ai_tex_move_layer", text="", icon='TRIA_UP').direction = 'UP'
        side.operator("rextools3.ai_tex_move_layer", text="", icon='TRIA_DOWN').direction = 'DOWN'
        side.operator("rextools3.ai_tex_delete_layer", text="", icon='TRASH').index = ai.active_index
        self._draw_running(col, obj)
        layer = lay.active_layer(obj)
        if layer is not None:
            col.separator()
            col.prop(layer, "opacity")
            if lay.painting(context):
                row = col.row(align=True)
                row.operator("rextools3.ai_tex_paint_done", icon='CHECKMARK')
            else:
                col.operator("rextools3.ai_tex_paint_mask", icon='BRUSH_DATA')
            col.operator("rextools3.ai_tex_reset_mask", icon='LOOP_BACK')
            col.operator("rextools3.ai_tex_regenerate", icon='FILE_REFRESH').index = ai.active_index
            col.operator("rextools3.ai_tex_reproject", icon='MOD_UVPROJECT').index = ai.active_index
            if layer.prompt:
                col.label(text=f"Prompt: {layer.prompt[:60]}")
            if layer.status == 'EMPTY' and layer.uid not in ai_tex_job.JOBS:
                col.label(text="No request running for this layer (interrupted). Press Regenerate.", icon='ERROR')
            elif layer.message:
                col.label(text=layer.message[:80], icon='ERROR' if layer.status == 'FAILED' else 'INFO')
        if context.scene.get("rex_ai_tex_saved_res") is not None:
            col.operator("rextools3.ai_tex_view_restore", icon='SCREEN_BACK')

    def draw(self, context):
        layout = self.layout
        s = context.scene.rex_ai_tex_settings
        self._draw_layers(context, layout, context.active_object)

        col = draw_section(layout, "Generate", icon='SHADERFX')
        col.template_ID(s, "reference_image", open="image.open")
        col.prop(s, "prompt", text="")
        col.row().prop(s, "quality", expand=True)
        sub = col.column(align=True)
        sub.prop(s, "image_model")
        col.prop(s, "mask_resolution")
        col.prop(s, "show_frame")
        draw_call_to_action(col, "rextools3.ai_tex_generate", "Generate From View", icon='SHADERFX')

        col = draw_section(layout, "Projection", icon='MOD_UVPROJECT')
        col.prop(s, "depth")
        col.prop(s, "depth_feather")
        row = col.row(align=True)
        row.prop(s, "angle_start")
        row.prop(s, "angle_end")

        col = draw_section(layout, "Finish", icon='CHECKMARK')
        draw_call_to_action(col, "rextools3.ai_tex_bake", "Bake to Base Texture", icon='CHECKMARK')
        col.operator("rextools3.view_edit_save_textures", icon='FILE_TICK')
