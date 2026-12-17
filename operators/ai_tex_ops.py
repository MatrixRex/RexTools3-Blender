"""AI Texturing operators: generate a projection layer from the viewport, regenerate, delete, reorder,
re-project, bake.

These are not undoable on purpose: undo does not restore generated image buffers and would desync the layers,
their images and the material nodes.
"""
import bpy
from bpy.props import EnumProperty, IntProperty

from ..core import notify
from ..core import ai_tex_layers as lay
from ..core import ai_tex_nodes
from ..core import ai_tex_base
from ..core import ai_tex_capture as cap
from ..core import ai_tex_job as job


def _mesh(context):
    obj = context.active_object
    return obj if obj is not None and obj.type == 'MESH' else None


def _uid_at(obj, index):
    layers = obj.rex_ai_tex.layers
    if index < 0:
        index = obj.rex_ai_tex.active_index
    return layers[index].uid if 0 <= index < len(layers) else None


def _stop_painting(context):
    if lay.painting(context):
        bpy.ops.rextools3.ai_tex_paint_done()


class REXTOOLS3_OT_ai_tex_generate(bpy.types.Operator):
    """Project a new AI texture layer from the current viewport view"""
    bl_idname = "rextools3.ai_tex_generate"
    bl_label = "Generate From View"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return (cap.viewport(context) is not None and _mesh(context) is not None
                and context.mode in ('OBJECT', 'PAINT_TEXTURE'))

    def execute(self, context):
        obj = _mesh(context)
        _, region, rv3d, space = cap.viewport(context)
        _stop_painting(context)
        try:
            made = ai_tex_base.ensure_base_textures(obj, int(context.scene.rex_ai_tex_settings.mask_resolution))
        except Exception as e:
            notify.error(f"AI Texturing: {e}")
            return {'CANCELLED'}
        if made:
            notify.info(f"Added a base colour texture to {made} material slot(s)")
        if any(s.material and s.material.users > 1 for s in obj.material_slots):
            notify.warning("A material is shared with other objects: they will show the projection too")
        n = len(obj.rex_ai_tex.layers) + 1
        name = f"AITex_Cam_{obj.name}_{n}"
        while name in bpy.data.objects:
            n += 1
            name = f"AITex_Cam_{obj.name}_{n}"
        camera = cap.make_camera(context.scene, name)
        cap.fit_square_to_view(camera, region, rv3d, space, context.scene)
        uid = lay.add_layer(obj, camera, int(context.scene.rex_ai_tex_settings.mask_resolution))
        try:
            job.start(context, obj, uid)
        except Exception as e:
            lay.delete_layer(obj, uid)
            notify.error(f"AI Texturing: {e}")
            return {'CANCELLED'}
        notify.info("Generating... the layer appears when the answer arrives")
        return {'FINISHED'}


class REXTOOLS3_OT_ai_tex_regenerate(bpy.types.Operator):
    """Generate this layer again from its camera (the painted mask is kept)"""
    bl_idname = "rextools3.ai_tex_regenerate"
    bl_label = "Regenerate"
    bl_options = {'REGISTER'}

    index: IntProperty(default=-1, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _mesh(context) is not None and context.mode in ('OBJECT', 'PAINT_TEXTURE')

    def execute(self, context):
        obj = _mesh(context)
        uid = _uid_at(obj, self.index)
        found = lay.find(uid) if uid else None
        if found is None or found[1].camera is None:
            notify.error("This layer has no camera to regenerate from")
            return {'CANCELLED'}
        if job.busy(uid):
            notify.warning("This layer is already generating")
            return {'CANCELLED'}
        _stop_painting(context)
        try:
            job.start(context, obj, uid)
        except Exception as e:
            notify.error(f"AI Texturing: {e}")
            return {'CANCELLED'}
        notify.info("Regenerating...")
        return {'FINISHED'}


class REXTOOLS3_OT_ai_tex_delete_layer(bpy.types.Operator):
    """Delete this projection layer with its camera, mask and images"""
    bl_idname = "rextools3.ai_tex_delete_layer"
    bl_label = "Delete Layer"
    bl_options = {'REGISTER'}

    index: IntProperty(default=-1, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        obj = _mesh(context)
        return obj is not None and len(obj.rex_ai_tex.layers) > 0

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        obj = _mesh(context)
        uid = _uid_at(obj, self.index)
        found = lay.find(uid) if uid else None
        if found is None:
            return {'CANCELLED'}
        cam = found[1].camera
        if cam is not None and context.scene.camera == cam and context.scene.get("rex_ai_tex_saved_res"):
            bpy.ops.rextools3.ai_tex_view_restore()
        if lay.painting(context) and lay.active_layer(obj).uid == uid:
            bpy.ops.rextools3.ai_tex_paint_done()
        job.JOBS.pop(uid, None)
        lay.delete_layer(obj, uid)
        ai_tex_nodes.rebuild(obj)
        return {'FINISHED'}


class REXTOOLS3_OT_ai_tex_move_layer(bpy.types.Operator):
    """Move the active layer up or down the stack"""
    bl_idname = "rextools3.ai_tex_move_layer"
    bl_label = "Move Layer"
    bl_options = {'REGISTER'}

    direction: EnumProperty(items=[('UP', "Up", ""), ('DOWN', "Down", "")], default='UP')

    @classmethod
    def poll(cls, context):
        obj = _mesh(context)
        return obj is not None and len(obj.rex_ai_tex.layers) > 1

    def execute(self, context):
        obj = _mesh(context)
        ai = obj.rex_ai_tex
        i = ai.active_index
        j = i - 1 if self.direction == 'UP' else i + 1
        if not (0 <= i < len(ai.layers) and 0 <= j < len(ai.layers)):
            return {'CANCELLED'}
        ai.layers.move(i, j)
        ai.active_index = j
        ai_tex_nodes.rebuild(obj)
        return {'FINISHED'}


class REXTOOLS3_OT_ai_tex_reproject(bpy.types.Operator):
    """Project this layer's answer again with the current Depth and Fade settings"""
    bl_idname = "rextools3.ai_tex_reproject"
    bl_label = "Re-project"
    bl_options = {'REGISTER'}

    index: IntProperty(default=-1, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _mesh(context) is not None and context.mode in ('OBJECT', 'PAINT_TEXTURE')

    def execute(self, context):
        from ..core import view_capture as vc
        obj = _mesh(context)
        uid = _uid_at(obj, self.index)
        found = lay.find(uid) if uid else None
        if found is None or found[1].view_image is None:
            notify.error("Nothing to re-project: generate this layer first")
            return {'CANCELLED'}
        if job.busy(uid):
            notify.warning("This layer is generating")
            return {'CANCELLED'}
        view = cap.view_from_snapshot(found[1])
        edit = vc.image_to_array(found[1].view_image)
        try:
            stats = job.project(obj, uid, view, edit)
        except Exception as e:
            notify.error(f"AI Texturing: {e}")
            return {'CANCELLED'}
        found = lay.find(uid)
        if found is not None:
            found[1].status = 'READY'
            found[1].message = f"Re-projected ({stats['texels']:,} texels)"
        notify.success("Re-projected")
        return {'FINISHED'}


class REXTOOLS3_OT_ai_tex_bake(bpy.types.Operator):
    """Merge all visible layers into the base texture and delete them"""
    bl_idname = "rextools3.ai_tex_bake"
    bl_label = "Bake to Base Texture"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = _mesh(context)
        return (obj is not None and len(obj.rex_ai_tex.layers) > 0 and not job.busy_object(obj)
                and context.mode in ('OBJECT', 'PAINT_TEXTURE'))

    def execute(self, context):
        obj = _mesh(context)
        _stop_painting(context)
        changed = ai_tex_nodes.bake(obj)
        if changed:
            notify.success(f"Baked into {', '.join(changed)}")
        else:
            notify.warning("No visible layer had a result to bake")
        return {'FINISHED'}


def register():
    lay.register()


def unregister():
    lay.unregister()
    job.unregister()
