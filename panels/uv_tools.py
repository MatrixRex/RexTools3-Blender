import bpy
from ..ui.utils import draw_section, draw_input_group, draw_call_to_action
from ..core.uv_pack.settings import auto_padding_px

class REXTools3UVPanel(bpy.types.Panel):
    bl_label = "UV Tools"
    bl_idname = "VIEW3D_PT_rextools3_uv_tools"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RexTools3"
    
    
    @classmethod
    def poll(cls, context):
        try:
            addon_name = ".".join(__package__.split(".")[:3]) if __package__ and __package__.startswith("bl_ext.") else (__package__.partition('.')[0] if __package__ else "RexTools3")
            prefs = context.preferences.addons[addon_name].preferences
            if not prefs.enable_uv_tools:
                return False
        except Exception:
            pass
        return context.mode in {'OBJECT', 'EDIT_MESH'}
    
    def draw(self, context):
        layout = self.layout
        
        # Section 1: UV Seams
        if context.mode == 'OBJECT':
            box = layout.box()
            box.label(text="Seams", icon='STRANDS')
            col = box.column(align=True)
            col.operator("rextools3.uv_from_sharp", text="Seam From Sharp", icon='MOD_EDGESPLIT')

        # Section 2: Packing
        props = context.scene.rex_uv_pack_props
        col = draw_section(layout, "Packing", icon='UV_DATA')
        draw_input_group(col, "Texture", props, "texture_size")
        draw_input_group(col, "Mips Protected", props, "mips_protected")
        draw_input_group(col, "Min Coverage", props, "min_coverage")
        draw_input_group(col, "Rotation", props, "rotation")
        col.prop(props, "normalize_density")
        col.prop(props, "stack_duplicates")

        pad = props.padding_override or auto_padding_px(int(props.texture_size), props.mips_protected)
        col.label(text=f"Padding: {pad} px", icon='TEXTURE')

        row = col.row()
        row.prop(props, "show_advanced", text="Advanced",
                 icon='TRIA_DOWN' if props.show_advanced else 'TRIA_RIGHT', emboss=False)
        if props.show_advanced:
            adv = col.box().column(align=True)
            draw_input_group(adv, "Padding Override", props, "padding_override")
            draw_input_group(adv, "Time Budget", props, "time_budget")
            draw_input_group(adv, "Seed", props, "seed")

        draw_call_to_action(col, "rextools3.uv_pack", "Pack UVs", icon='PACKAGE')
