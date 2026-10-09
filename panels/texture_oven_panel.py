import bpy
from ..ui.utils import draw_section, draw_call_to_action

class REXTOOLS3_PT_TextureOvenPanel(bpy.types.Panel):
    bl_label = "Texture Oven"
    bl_idname = "REXTOOLS3_PT_TextureOvenPanel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Texture Oven"

    @classmethod
    def poll(cls, context):
        try:
            addon_name = ".".join(__package__.split(".")[:3]) if __package__ and __package__.startswith("bl_ext.") else (__package__.partition('.')[0] if __package__ else "RexTools3")
            prefs = context.preferences.addons[addon_name].preferences
            if not prefs.enable_texture_oven:
                return False
        except Exception:
            pass
        return context.mode == 'OBJECT'

    def draw(self, context):
        layout = self.layout
        props = context.scene.rex_texture_oven_props

        # 1. Mesh Selection Section
        mesh_sec = draw_section(layout, "Mesh Selection", icon='MESH_DATA')
        
        # Target picker
        mesh_sec.prop(props, "target_object", text="Target (Low)")

        # Source picker
        mesh_sec.prop(props, "source_object", text="Source (High)")

        mesh_sec.operator("rextools3.texture_oven_auto_add", text="Auto Add", icon='AUTO')

        target = props.target_object
        if target and target.type == 'MESH' and not target.data.uv_layers:
            warn = mesh_sec.column(align=True)
            warn.alert = True
            warn.label(text="No UV map found on Low", icon='ERROR')
            warn.label(text="Auto unwrap (Smart UV) will be used")

        # 2. Bake Settings & Trigger
        if props.target_object and props.source_object:
            bake_sec = draw_section(layout, "Bake Settings", icon='RENDER_STILL')
            row = bake_sec.row(align=True)
            row.prop(props, "bake_maps", expand=True)
            bake_sec.prop(props, "resolution", text="Resolution")
            if 'AO' in props.bake_maps:
                bake_sec.prop(props, "ao_sample_count", text="AO Samples")
            bake_sec.prop(props, "cage_extrusion")
            bake_sec.prop(props, "max_ray_distance")

            out_sec = draw_section(layout, "Output Folder", icon='EXPORT')
            out_sec.prop(props, "save_directory", text="")
            if not props.save_directory:
                out_sec.label(text="Empty: //textures next to the .blend", icon='INFO')

            draw_call_to_action(layout, "rextools3.texture_oven_bake", "Bake Textures", icon='RENDER_STILL', type='PRIMARY')
