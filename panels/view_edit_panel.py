"""View Edit panel: repaint a masked area of a texture with Thundercloud GPT Image, from the viewport (one view)
or from a mask painted on the mesh (several views in one grid)."""
import bpy
from bpy.types import Panel

from ..core import surface_mask
from ..core import view_edit_session as session
from ..ui.utils import draw_section, draw_call_to_action


class REXTOOLS3_PT_view_edit(Panel):
    bl_label = "View Edit"
    bl_idname = "VIEW3D_PT_rextools3_view_edit"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RexTools3"
    bl_parent_id = "VIEW3D_PT_rextools3_meshy"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return getattr(context.scene, "rex_view_edit_props", None) is not None

    def draw_header(self, context):
        self.layout.label(icon='TPAINT_HLT')

    def draw(self, context):
        layout = self.layout
        props = context.scene.rex_view_edit_props
        s = session.get()

        layout.row().prop(props, "mode", expand=True)

        col = draw_section(layout, "1. Mask", icon='BRUSH_DATA')
        if props.mode == 'SCREEN':
            col.prop(props, "brush_size")
            col.prop(props, "isolate")
            draw_call_to_action(col, "rextools3.view_edit_paint_mask", "Paint Mask in View", icon='BRUSH_DATA')
            if s["mode"] == "SCREEN" and s["obj"]:
                col.label(text=f"Captured: {s['obj']}", icon='CHECKMARK')
        else:
            obj = context.active_object
            col.prop(props, "mask_resolution")
            col.prop(props, "grid_views")
            col.prop(props, "mask_margin")
            col.prop(props, "keep_mask")
            if context.mode == 'PAINT_TEXTURE':
                col.label(text="White paints, X swaps to black (erase)", icon='INFO')
                draw_call_to_action(col, "rextools3.view_edit_surface_mask_done", "Done Painting",
                                    icon='CHECKMARK')
            else:
                draw_call_to_action(col, "rextools3.view_edit_surface_mask", "Paint Mask on Mesh",
                                    icon='BRUSH_DATA')
            row = col.row(align=True)
            has_mask = obj is not None and surface_mask.get_mask(obj) is not None
            row.label(text="Mask painted" if has_mask else "No mask yet",
                      icon='CHECKMARK' if has_mask else 'INFO')
            row.operator("rextools3.view_edit_surface_mask_clear", text="", icon='TRASH')

        col = draw_section(layout, "2. Edit (Thundercloud)", icon='SHADERFX')
        col.prop(props, "prompt", text="")
        col.prop(props, "reference_image")
        row = col.row(align=True)
        row.prop(props, "quality", expand=True)
        sub = col.column(align=True)
        sub.prop(props, "image_model")
        sub.prop(props, "chat_model")
        draw_call_to_action(col, "rextools3.view_edit_generate", "Generate", icon='SHADERFX')

        col = draw_section(layout, "3. Adjust (live)", icon='MOD_UVPROJECT')
        col.prop(props, "layer_opacity")
        if props.mode != 'SCREEN':
            col.prop(props, "edge_grow")
            col.prop(props, "edge_softness")
            col.prop(props, "fill_hidden")
        sub = col.column(align=True)
        sub.active = props.mode == 'SCREEN' or not props.fill_hidden  # with Fill on, the mask alone decides
        sub.prop(props, "depth")
        sub.prop(props, "depth_feather")
        row = sub.row(align=True)
        row.prop(props, "angle_start")
        row.prop(props, "angle_end")
        row = col.row(align=True)
        row.operator("rextools3.view_edit_reproject", icon='MOD_UVPROJECT')
        row.operator("rextools3.view_edit_revert", icon='LOOP_BACK')

        col = draw_section(layout, "4. Finish", icon='CHECKMARK')
        col.label(text="The edit is a layer until applied", icon='INFO')
        draw_call_to_action(col, "rextools3.view_edit_apply", "Apply to Texture", icon='CHECKMARK')
        row = col.row(align=True)
        row.operator("rextools3.view_edit_save_textures", icon='FILE_TICK')
        row.operator("rextools3.view_edit_discard", icon='TRASH')

        if s["message"]:
            box = layout.box()
            icon = 'TIME' if s["status"] == "GENERATING" else ('ERROR' if s["error"] else 'INFO')
            box.label(text=s["message"], icon=icon)
            if s["error"]:
                box.label(text=s["error"][:120])
