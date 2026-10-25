import bpy

from ..ui.utils import draw_call_to_action, draw_section


class RexTools3RetopoPanel(bpy.types.Panel):
    bl_label = "Retopo"
    bl_idname = "VIEW3D_PT_rextools3_retopo"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RexTools3"

    @classmethod
    def poll(cls, context):
        try:
            addon_name = ".".join(__package__.split(".")[:3]) if __package__ and __package__.startswith("bl_ext.") else (__package__.partition('.')[0] if __package__ else "RexTools3")
            prefs = context.preferences.addons[addon_name].preferences
            if not prefs.enable_retopo_tools:
                return False
        except Exception:
            pass
        return context.mode == 'OBJECT'

    def draw(self, context):
        col = draw_section(self.layout, "Box Retopo", icon='MESH_CUBE')
        col.label(text="Crates, boxes, square pillars")
        draw_call_to_action(col, "rextools3.box_retopo", "Box Retopo", icon='MOD_REMESH')

        col = draw_section(self.layout, "Loop Retopo", icon='MESH_CYLINDER')
        col.label(text="Pillars, columns, statues, vases")
        draw_call_to_action(col, "rextools3.loop_retopo", "Loop Retopo", icon='MOD_REMESH')

        col = draw_section(self.layout, "Plane Grid Retopo", icon='MESH_GRID')
        col.label(text="Hollow boxes, recesses, L-shapes")
        draw_call_to_action(col, "rextools3.plane_grid_retopo", "Plane Grid Retopo", icon='MOD_REMESH')

        col = draw_section(self.layout, "Region Retopo", icon='MOD_DECIM')
        col.label(text="Baking lows: wraps the silhouette")
        draw_call_to_action(col, "rextools3.region_retopo", "Region Retopo", icon='MOD_REMESH')
