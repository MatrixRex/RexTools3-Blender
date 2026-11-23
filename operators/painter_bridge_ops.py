import os

import bpy
from bpy.types import Operator

from ..core import notify
from ..core import painter_bridge as bridge
from ..core import painter_textures


def _selected_meshes(context):
    objs = [o for o in context.selected_objects if o.type == 'MESH']
    if not objs and context.active_object and context.active_object.type == 'MESH':
        objs = [context.active_object]
    return objs


def resolve_asset(context, objects=None):
    """Asset name from the panel field, the object's existing link, or the active object's name."""
    props = context.scene.rex_painter_bridge_props
    if props.asset_name.strip():
        return bridge.clean_asset_name(props.asset_name.strip())
    candidates = [context.active_object] + list(objects or [])
    for obj in candidates:
        if bridge.asset_of(obj):
            return bridge.asset_of(obj)
    obj = context.active_object or (objects[0] if objects else None)
    return bridge.clean_asset_name(obj.name) if obj else ""


def _bridge_root(op, props):
    root = bridge.work_root(props)
    if not root:
        op.report({'ERROR'}, "Save the .blend first, or set an absolute Bridge Folder")
    return root


def _wake_painter(op, exe, plugin_updated, sent_message):
    """Make sure a Painter with the bridge plugin will read the job just written."""
    if not bridge.painter_running(exe):
        try:
            bridge.launch_painter(exe)
        except Exception as e:  # noqa: BLE001
            op.report({'ERROR'}, f"Could not start Painter: {e}")
            return False
        notify.info("Starting Substance 3D Painter. The job runs once it has loaded")
        return True
    if bridge.plugin_alive() and not plugin_updated:
        notify.success(sent_message)
        return True
    msg = ("Painter is open but the RexTools bridge isn't loaded yet. In Painter use "
           "Python > Reload Plugins Folder (or restart Painter); the job is waiting")
    op.report({'WARNING'}, msg)
    notify.warning(msg)
    return True


class REXTOOLS3_OT_painter_send(Operator):
    bl_idname = "rextools3.painter_send"
    bl_label = "Send to Painter"
    bl_description = ("Export the selected meshes to Substance 3D Painter. The first send creates "
                      "the Painter project; later sends update its mesh and keep your painting")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and bool(_selected_meshes(context))

    def execute(self, context):
        props = context.scene.rex_painter_bridge_props
        objects = _selected_meshes(context)

        exe = bridge.painter_exe(context)
        if not os.path.exists(exe):
            self.report({'ERROR'}, f"Substance 3D Painter not found at: {exe}. Set it in the add-on preferences")
            return {'CANCELLED'}
        root = _bridge_root(self, props)
        if not root:
            return {'CANCELLED'}

        no_uv = [o.name for o in objects if not o.data.uv_layers]
        if no_uv:
            self.report({'ERROR'}, f"Painter needs UVs. No UV map on: {', '.join(no_uv)}")
            return {'CANCELLED'}

        asset = resolve_asset(context, objects)
        paths = bridge.asset_paths(root, asset)
        first_send = not os.path.isfile(paths["spp"])

        # Painter makes one texture set per material, so every mesh needs one.
        bare = [o for o in objects if not any(s.material for s in o.material_slots)]
        if bare:
            mat = bpy.data.materials.get(asset) or bpy.data.materials.new(asset)
            mat.use_nodes = True
            for o in bare:
                if o.material_slots:
                    o.material_slots[0].material = mat
                else:
                    o.data.materials.append(mat)
            self.report({'INFO'}, f"Added material '{mat.name}' to {len(bare)} object(s) without one")

        try:
            bridge.export_fbx(context, objects, paths["fbx"])
        except Exception as e:  # noqa: BLE001
            self.report({'ERROR'}, f"FBX export failed: {e}")
            return {'CANCELLED'}

        textures = {}
        if first_send and props.send_textures:
            textures = bridge.collect_textures(objects, paths["source_dir"])

        for o in objects:
            o[bridge.ASSET_PROP] = asset

        plugin_updated = False
        try:
            if bridge.plugin_state() != 'ok':
                bridge.install_plugin()
                plugin_updated = True
        except Exception as e:  # noqa: BLE001
            self.report({'ERROR'}, f"Could not install the Painter plugin: {e}")
            return {'CANCELLED'}

        if not bridge.plugin_alive():
            bridge.clear_stale_jobs()
        template = bpy.path.abspath(props.template) if props.template else ""
        bridge.write_job(
            "send",
            asset=asset,
            fbx=paths["fbx"],
            spp=paths["spp"],
            texture_dir=paths["texture_dir"],
            file_format=props.file_format,
            resolution=int(props.resolution),
            template=template,
            textures=textures,
        )
        painter_textures.start_listening()

        verb = "Creating" if first_send else "Updating"
        if not _wake_painter(self, exe, plugin_updated, f"{verb} '{asset}' in Painter"):
            return {'CANCELLED'}
        return {'FINISHED'}


class REXTOOLS3_OT_painter_get_textures(Operator):
    bl_idname = "rextools3.painter_get_textures"
    bl_label = "Get Textures from Painter"
    bl_description = ("Ask Painter to export this asset's textures and load them onto its materials. "
                      "Painter's own 'To Blender' button does the same")
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and bool(_selected_meshes(context))

    def execute(self, context):
        props = context.scene.rex_painter_bridge_props
        objects = _selected_meshes(context)
        asset = resolve_asset(context, objects)
        root = _bridge_root(self, props)
        if not root:
            return {'CANCELLED'}
        paths = bridge.asset_paths(root, asset)
        if not os.path.isfile(paths["spp"]):
            self.report({'ERROR'}, f"No Painter project for '{asset}' yet. Send it to Painter first")
            return {'CANCELLED'}
        exe = bridge.painter_exe(context)
        if not os.path.exists(exe):
            self.report({'ERROR'}, f"Substance 3D Painter not found at: {exe}")
            return {'CANCELLED'}

        plugin_updated = False
        if bridge.plugin_state() != 'ok':
            bridge.install_plugin()
            plugin_updated = True
        if not bridge.plugin_alive():
            bridge.clear_stale_jobs()
        bridge.write_job(
            "export",
            asset=asset,
            spp=paths["spp"],
            texture_dir=paths["texture_dir"],
            file_format=props.file_format,
        )
        painter_textures.start_listening()
        if not _wake_painter(self, exe, plugin_updated, f"Asking Painter to export '{asset}'"):
            return {'CANCELLED'}
        return {'FINISHED'}


class REXTOOLS3_OT_painter_load_folder(Operator):
    bl_idname = "rextools3.painter_load_folder"
    bl_label = "Load Exported Textures"
    bl_description = ("Load the textures already in this asset's Painter export folder, "
                      "without asking Painter. Use after exporting by hand in Painter")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and bool(_selected_meshes(context))

    def execute(self, context):
        props = context.scene.rex_painter_bridge_props
        objects = _selected_meshes(context)
        asset = resolve_asset(context, objects)
        root = _bridge_root(self, props)
        if not root:
            return {'CANCELLED'}
        paths = bridge.asset_paths(root, asset)
        textures = painter_textures.scan_texture_dir(paths["texture_dir"], asset)
        if not textures:
            self.report({'WARNING'}, f"No exported textures in {paths['texture_dir']}")
            return {'CANCELLED'}
        for o in objects:
            if not bridge.asset_of(o):
                o[bridge.ASSET_PROP] = asset
        touched, wired, unmatched = painter_textures.apply_textures(
            context, asset, textures, None, import_height=props.import_height)
        if unmatched:
            self.report({'WARNING'}, f"No material named: {', '.join(unmatched)}")
        notify.success(f"Loaded textures on {touched} material(s), {wired} new map(s) wired")
        return {'FINISHED'}


class REXTOOLS3_OT_painter_open_folder(Operator):
    bl_idname = "rextools3.painter_open_folder"
    bl_label = "Open Asset Folder"
    bl_description = "Open this asset's Painter bridge folder in the file browser"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        props = context.scene.rex_painter_bridge_props
        root = _bridge_root(self, props)
        if not root:
            return {'CANCELLED'}
        asset = resolve_asset(context, _selected_meshes(context))
        folder = bridge.asset_paths(root, asset)["dir"] if asset else root
        if not os.path.isdir(folder):
            folder = root
        if not os.path.isdir(folder):
            self.report({'WARNING'}, "Nothing has been sent to Painter yet")
            return {'CANCELLED'}
        bpy.ops.wm.path_open(filepath=folder)
        return {'FINISHED'}


class REXTOOLS3_OT_painter_install_plugin(Operator):
    bl_idname = "rextools3.painter_install_plugin"
    bl_label = "Install Painter Plugin"
    bl_description = ("Copy the RexTools bridge plugin into Painter's python/startup folder. "
                      "Send to Painter does this for you when needed")
    bl_options = {'REGISTER'}

    def execute(self, context):
        try:
            path = bridge.install_plugin()
        except Exception as e:  # noqa: BLE001
            self.report({'ERROR'}, f"Could not install the Painter plugin: {e}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Installed: {path}")
        notify.success("Painter plugin installed. Restart Painter or use Python > Reload Plugins Folder")
        return {'FINISHED'}
