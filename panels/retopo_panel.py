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


class RexTools3DrawRetopoPanel(bpy.types.Panel):
    bl_label = "Draw Retopo"
    bl_idname = "VIEW3D_PT_rextools3_draw_retopo"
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
        return context.mode == 'EDIT_MESH'

    def draw(self, context):
        props = context.scene.rex_draw_retopo_props
        col = draw_section(self.layout, "Draw Retopo", icon='MESH_GRID')
        col.label(text="Draws onto the other visible meshes")
        draw_call_to_action(col, "rextools3.draw_retopo", "Start Drawing", icon='GREASEPENCIL')
        col.operator("rextools3.tweak_retopo_patch", text="Tweak Selected Patch", icon='MOD_LATTICE')

        col.separator()
        col.row(align=True).prop(props, "draw_mode", expand=True)
        if props.draw_mode == 'LASSO':
            col.row(align=True).prop(props, "lasso_fill", expand=True)
        elif props.draw_mode == 'CONNECT':
            col.row(align=True).prop(props, "connect_pick", expand=True)
            col.row(align=True).prop(props, "connect_fill", expand=True)

        col = draw_section(self.layout, "Patch", icon='MOD_SHRINKWRAP')
        col.prop(props, "edge_length")
        col.prop(props, "strip_width")
        col.prop(props, "relax_steps")
        col.prop(props, "project_angle")
        col.prop(props, "weld")
        col.prop(props, "offset")
        col.prop(props, "lift_curves")

        col = draw_section(self.layout, "Brush", icon='MOD_SMOOTH')
        col.prop(props, "brush_radius")
        col.prop(props, "brush_strength")

        overlay = getattr(context.space_data, "overlay", None)
        if overlay is not None and hasattr(overlay, "show_retopology"):
            col = draw_section(self.layout, "Display", icon='SNAP_FACE')
            col.prop(overlay, "show_retopology", text="Retopology Overlay")
