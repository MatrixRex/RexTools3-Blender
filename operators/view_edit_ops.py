"""View Edit: send the request to Thundercloud, project the answer into an edit layer, remove or bake the layer,
save the textures."""
import bpy

from ..core import notify
from ..core import surface_mask
from ..core import edit_layer
from ..core import view_capture
from ..core import view_edit_session as session
from .view_edit_erase_ops import erasing


def view_viewport(context):
    """(context, region, region_3d, space) of the 3D Viewport the button was pressed in, or None."""
    area = context.area
    if area is None or area.type != 'VIEW_3D':
        return None
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    space = area.spaces.active
    if region is None or space.region_3d is None:
        return None
    return context, region, space.region_3d, space


def _edit_object(context):
    """The object whose edit the buttons act on: the session's, else the active one."""
    obj = bpy.data.objects.get(session.get()["obj"])
    return obj or context.active_object


class REXTOOLS3_OT_view_edit_generate(bpy.types.Operator):
    """Send the mask and views to Thundercloud (GPT Image inpaint). The answer is projected when it arrives"""
    bl_idname = "rextools3.view_edit_generate"
    bl_label = "Generate"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        if session.busy():
            return False
        props = context.scene.rex_view_edit_props
        obj = context.active_object
        if props.mode == 'REFINE':
            return (obj is not None and obj.type == 'MESH' and context.mode == 'OBJECT'
                    and view_viewport(context) is not None)
        if props.mode in ('SURFACE', 'SEQUENTIAL'):
            return obj is not None and obj.type == 'MESH' and surface_mask.get_mask(obj) is not None
        return session.get()["clean"] is not None

    def execute(self, context):
        props = context.scene.rex_view_edit_props
        if props.mode != 'REFINE' and not props.prompt.strip():
            notify.warning("Write what to paint in the mask first")
            return {'CANCELLED'}
        obj = context.active_object
        if props.mode not in ('SCREEN', 'REFINE') and obj is not None and obj.mode == 'TEXTURE_PAINT':
            bpy.ops.rextools3.view_edit_surface_mask_done()
        try:
            session.generate(props, obj, view_viewport(context) if props.mode == 'REFINE' else None)
        except Exception as e:
            notify.error(f"View Edit: {e}")
            return {'CANCELLED'}
        notify.info("Sent to Thundercloud. This takes about a minute")
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_reproject(bpy.types.Operator):
    """Project the answer again with the current Depth and Fade settings (sliders do this on their own)"""
    bl_idname = "rextools3.view_edit_reproject"
    bl_label = "Re-project"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return bool(session.get()["edits"]) and not session.busy()

    def execute(self, context):
        try:
            stats = session.apply(context.scene.rex_view_edit_props)
        except Exception as e:
            notify.error(f"View Edit: {e}")
            return {'CANCELLED'}
        session.get()["message"] = f"Projected ({stats['texels']:,} texels)."
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_revert(bpy.types.Operator):
    """Remove the edit layer, so the texture shows as it was. Re-project brings the edit back"""
    bl_idname = "rextools3.view_edit_revert"
    bl_label = "Remove Edit"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = _edit_object(context)
        return obj is not None and edit_layer.has_layer(obj) and not session.busy()

    def execute(self, context):
        obj = _edit_object(context)
        if erasing(context):
            bpy.ops.rextools3.view_edit_erase_done()
        if session.get()["obj"] == obj.name:
            session.remove_edit()
        else:
            edit_layer.discard(obj)
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_apply(bpy.types.Operator):
    """Write the edit layer into the texture for good (needed before exporting) and end the edit"""
    bl_idname = "rextools3.view_edit_apply"
    bl_label = "Apply to Texture"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = _edit_object(context)
        return obj is not None and edit_layer.has_layer(obj) and not session.busy()

    def execute(self, context):
        obj = _edit_object(context)
        if erasing(context):
            bpy.ops.rextools3.view_edit_erase_done()
        changed = session.bake_edit(obj, context.scene.rex_view_edit_props)
        notify.success(f"Applied to {', '.join(changed)}. Save Textures to write the files")
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_discard(bpy.types.Operator):
    """Forget the views and answer. An edit layer stays (Apply or Remove it)"""
    bl_idname = "rextools3.view_edit_discard"
    bl_label = "Discard"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        s = session.get()
        return bool(s["obj"]) and not session.busy()

    def execute(self, context):
        session.clear()
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_save_textures(bpy.types.Operator):
    """Save the active object's changed textures to their image files"""
    bl_idname = "rextools3.view_edit_save_textures"
    bl_label = "Save Textures"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and any(img.is_dirty for img in view_capture.target_images(obj).values())

    def execute(self, context):
        saved, skipped = [], []
        for img in {i.name: i for i in view_capture.target_images(context.active_object).values()}.values():
            if not img.is_dirty:
                continue
            if img.packed_file:
                img.pack()
                saved.append(img.name)
            elif img.filepath:
                img.save()
                saved.append(img.name)
            else:
                skipped.append(img.name)
        if skipped:
            notify.warning(f"No file to save to: {', '.join(skipped)} (save it from the Image Editor)")
        if saved:
            notify.success(f"Saved {', '.join(saved)}")
        return {'FINISHED'}


def register():
    edit_layer.register()  # core/ is not scanned by auto_load: pack edit layers on save from here


def unregister():
    edit_layer.unregister()
