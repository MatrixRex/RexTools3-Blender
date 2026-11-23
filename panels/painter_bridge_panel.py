import os

from bpy.types import Panel

from ..ui import utils
from ..core import painter_bridge as bridge
from ..operators.painter_bridge_ops import resolve_asset, _selected_meshes


class REXTOOLS3_PT_PainterBridge(Panel):
    bl_label = "Painter Bridge"
    bl_idname = "VIEW3D_PT_rextools3_painter_bridge"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RexTools3"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        prefs = bridge.addon_prefs(context)
        if prefs is not None and not getattr(prefs, "enable_painter_bridge", True):
            return False
        return context.mode == 'OBJECT'

    def draw(self, context):
        layout = self.layout
        props = context.scene.rex_painter_bridge_props
        objects = _selected_meshes(context)
        asset = resolve_asset(context, objects) if objects else ""

        # Asset status
        col = utils.draw_section(layout, "Asset", icon='OBJECT_DATA')
        col.prop(props, "asset_name", text="Name", placeholder=asset or "Active object name")
        root = bridge.work_root(props)
        if not objects:
            col.label(text="Select the meshes to paint", icon='INFO')
        elif root is None:
            col.label(text="Save the .blend first", icon='ERROR')
        else:
            has_project = os.path.isfile(bridge.asset_paths(root, asset)["spp"])
            if has_project:
                col.label(text=f"'{asset}' has a Painter project", icon='CHECKMARK')
            else:
                col.label(text=f"'{asset}' will get a new Painter project", icon='INFO')

        layout.separator()

        # Round trip
        col = utils.draw_section(layout, "Round Trip", icon='BRUSH_DATA')
        utils.draw_call_to_action(col, "rextools3.painter_send", "Send to Painter", icon='EXPORT')
        col.separator()
        utils.draw_call_to_action(col, "rextools3.painter_get_textures", "Get Textures from Painter", icon='IMPORT')
        col.separator()
        row = col.row(align=True)
        row.operator("rextools3.painter_load_folder", text="Load Exported", icon='FILE_REFRESH')
        row.operator("rextools3.painter_open_folder", text="Open Folder", icon='FILE_FOLDER')

        layout.separator()

        # Settings
        col = utils.draw_section(layout, "Settings", icon='TOOL_SETTINGS')
        col.prop(props, "work_dir", text="Folder")
        row = col.row(align=True)
        row.prop(props, "resolution", text="")
        row.prop(props, "file_format", text="")
        col.prop(props, "send_textures")
        col.prop(props, "import_height")
        col.prop(props, "template", text="Template")

        state = bridge.plugin_state()
        sub = col.row(align=True)
        if state == 'ok':
            alive = bridge.plugin_alive()
            sub.label(text="Painter plugin: connected" if alive else "Painter plugin: installed",
                      icon='LINKED' if alive else 'UNLINKED')
        else:
            sub.label(text="Painter plugin: not installed" if state == 'missing' else "Painter plugin: update ready",
                      icon='ERROR')
            sub.operator("rextools3.painter_install_plugin", text="", icon='PLUGIN')
