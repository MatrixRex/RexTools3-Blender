import bpy
from bpy.types import Menu

from ..core import uv_checker
from .flat_view_ops import is_flat_view

addon_keymaps = []

class VIEW3D_MT_rex_shading_pie(Menu):
    bl_idname = "VIEW3D_MT_rex_shading_pie"
    bl_label = "Rex Shading"

    def draw(self, context):
        layout = self.layout
        pie = layout.menu_pie()
        view = context.space_data

        if not view or view.type != 'VIEW_3D':
            return

        # 1. West (Left): Wireframe
        pie.prop_enum(view.shading, "type", value='WIREFRAME')

        # 2. East (Right): Solid
        pie.prop_enum(view.shading, "type", value='SOLID')

        # 3. South (Bottom): X-Ray, with the extras grid hanging below it.
        # Pies only have 8 directions (a 9th item wraps onto West), so the grid
        # has to share this slot; X-Ray here is click-only, not flick-selectable.
        south = pie.column()
        if context.pose_object:
            south.prop(view.overlay, "show_xray_bone", icon='XRAY')
        else:
            xray_active = (
                (context.mode == 'EDIT_MESH') or
                (view.shading.type in {'SOLID', 'WIREFRAME'})
            )
            sub = south.row()
            sub.active = xray_active
            sub.prop(
                view.shading,
                "show_xray_wireframe" if (view.shading.type == 'WIREFRAME') else "show_xray",
                text="Toggle X-Ray",
                icon='XRAY',
            )

        gap = south.column()
        gap.separator()
        gap.scale_y = 2.0
        box = south.box()
        box.ui_units_x = 12
        grid = box.grid_flow(row_major=True, columns=2, even_columns=True, align=True)
        grid.operator(
            "rextools3.uv_checker_toggle",
            text="UV Checker",
            icon='TEXTURE',
            depress=uv_checker.any_applied(context.scene),
        )
        grid.operator(
            "rextools3.flat_view_toggle",
            text="Flat",
            icon='SHADING_TEXTURE',
            depress=is_flat_view(view.shading),
        )

        # 4. North (Top): Toggle Overlays
        pie.prop(view.overlay, "show_overlays", text="Toggle Overlays", icon='OVERLAY')

        # 5. North-West (Top-Left): Material Preview
        pie.prop_enum(view.shading, "type", value='MATERIAL')

        # 6. North-East (Top-Right): Rendered
        pie.prop_enum(view.shading, "type", value='RENDERED')

        # 7. South-West (Bottom-Left): Context-aware Retopo or Weight Contours
        if context.mode == 'EDIT_MESH' and hasattr(view.overlay, "show_retopology"):
            pie.prop(view.overlay, "show_retopology", text="Retopo", icon='MESH_DATA')
        elif context.mode == 'PAINT_WEIGHT' and hasattr(view.overlay, "show_wpaint_contours"):
            pie.prop(view.overlay, "show_wpaint_contours", text="Contours", icon='WPAINT_HLT')
        else:
            pie.separator()

        # 8. South-East (Bottom-Right): Show wireframe overlay toggle always
        if hasattr(view.overlay, "show_wireframes"):
            pie.prop(view.overlay, "show_wireframes", text="Wireframe Overlay", icon='SHADING_WIRE')
        else:
            pie.separator()


class VIEW3D_MT_rex_view_pie(Menu):
    bl_idname = "VIEW3D_MT_rex_view_pie"
    bl_label = "Rex View"

    def draw(self, context):
        layout = self.layout
        pie = layout.menu_pie()

        # 1. West (Left) - Orbit 90° Left
        op = pie.operator("view3d.view_orbit", text="Orbit 90° Left", icon='LOOP_BACK')
        op.type = 'ORBITLEFT'
        op.angle = 1.5707963

        # 2. East (Right) - Orbit 90° Right
        op = pie.operator("view3d.view_orbit", text="Orbit 90° Right", icon='LOOP_FORWARDS')
        op.type = 'ORBITRIGHT'
        op.angle = 1.5707963

        # 3. South (Bottom) - Bottom View
        op = pie.operator("view3d.view_axis", text="Bottom", icon='TRIA_DOWN')
        op.type = 'BOTTOM'

        # 4. North (Top) - Top View
        op = pie.operator("view3d.view_axis", text="Top", icon='TRIA_UP')
        op.type = 'TOP'

        # 5. North-West (Top-Left) - Back View
        op = pie.operator("view3d.view_axis", text="Back", icon='AXIS_FRONT')
        op.type = 'BACK'

        # 6. North-East (Top-Right) - Front View
        op = pie.operator("view3d.view_axis", text="Front", icon='AXIS_FRONT')
        op.type = 'FRONT'

        # 7. South-West (Bottom-Left) - Left View
        op = pie.operator("view3d.view_axis", text="Left", icon='TRIA_LEFT')
        op.type = 'LEFT'

        # 8. South-East (Bottom-Right) - Right View
        op = pie.operator("view3d.view_axis", text="Right", icon='TRIA_RIGHT')
        op.type = 'RIGHT'


def register():
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if kc:
        km = kc.keymaps.get('3D View')
        if not km:
            km = kc.keymaps.new(name='3D View', space_type='VIEW_3D')
        
        # Load preference state
        active_state = True
        try:
            addon_name = ".".join(__package__.split(".")[:3]) if __package__ and __package__.startswith("bl_ext.") else (__package__.partition('.')[0] if __package__ else "RexTools3")
            prefs = bpy.context.preferences.addons[addon_name].preferences
            active_state = prefs.enable_shading_pie
        except Exception:
            pass

        kmi = km.keymap_items.new(
            idname="wm.call_menu_pie",
            type='Z',
            value='PRESS',
        )
        kmi.properties.name = VIEW3D_MT_rex_shading_pie.bl_idname
        kmi.active = active_state
        addon_keymaps.append((km, kmi))

        kmi_view = km.keymap_items.new(
            idname="wm.call_menu_pie",
            type='W',
            value='PRESS',
        )
        kmi_view.properties.name = VIEW3D_MT_rex_view_pie.bl_idname
        kmi_view.active = active_state
        addon_keymaps.append((km, kmi_view))


def unregister():
    for km, kmi in addon_keymaps:
        km.keymap_items.remove(kmi)
    addon_keymaps.clear()
