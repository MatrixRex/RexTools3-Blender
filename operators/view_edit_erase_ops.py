"""View Edit: erase bad parts of a projected edit before applying it, by painting its keep mask on the mesh with
Blender's Texture Paint (black erases, white brings the edit back). The edit updates live while painting."""
import bpy

from ..core import notify
from ..core import edit_layer
from ..core import view_capture
from ..core import view_edit_session as session

_saved_paint = {}


def erasing(context):
    """Whether Texture Paint is painting a keep mask right now (Erase Edit)."""
    return context.mode == 'PAINT_TEXTURE' and _saved_paint.get("erase", False)


def _edit_object(context):
    obj = bpy.data.objects.get(session.get()["obj"])
    return obj if obj is not None and edit_layer.has_layer(obj) else context.active_object


def _set_active_nodes(obj, keep):
    """Make each material's keep mask node (keep=True) or its base colour texture node active. Texture Paint's
    material mode paints the active image node."""
    for slot in obj.material_slots:
        mat = slot.material
        if not mat or not mat.node_tree:
            continue
        nt = mat.node_tree
        base = view_capture.base_color_image(mat)
        node = nt.nodes.get(edit_layer.NODE_KEEP) if keep else next(
            (n for n in nt.nodes if n.type == 'TEX_IMAGE' and base is not None and n.image == base), None)
        if node is None:
            continue
        nt.nodes.active = node
        for i, img in enumerate(mat.texture_paint_images):
            if img == node.image:
                mat.paint_active_slot = i
                break


class REXTOOLS3_OT_view_edit_erase(bpy.types.Operator):
    """Paint on the mesh to erase bad parts of the edit (black), or bring them back (white, X swaps).
    The edit updates while you paint"""
    bl_idname = "rextools3.view_edit_erase"
    bl_label = "Erase Edit"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.type == 'MESH' and context.mode == 'OBJECT'
                and edit_layer.has_layer(obj) and not session.busy())

    def execute(self, context):
        obj = context.active_object
        props = context.scene.rex_view_edit_props
        for name in edit_layer.layers_of(obj):
            edit_layer.ensure_keep(name, int(props.mask_resolution))
        edit_layer.add_nodes(obj, props.layer_opacity, props.edge_grow, props.edge_softness)

        bpy.ops.object.mode_set(mode='TEXTURE_PAINT')
        _set_active_nodes(obj, keep=True)
        ip = context.scene.tool_settings.image_paint
        ups = ip.unified_paint_settings
        if not _saved_paint:
            _saved_paint.update(mode=ip.mode, canvas=ip.canvas, unified=ups.use_unified_color,
                                color=tuple(ups.color), secondary=tuple(ups.secondary_color),
                                occlude=ip.use_occlude, cull=ip.use_backface_culling, erase=True)
        ip.mode = 'MATERIAL'
        ip.use_occlude = True
        ip.use_backface_culling = True
        ups.use_unified_color = True
        ups.color = (0.0, 0.0, 0.0)
        ups.secondary_color = (1.0, 1.0, 1.0)

        space = context.space_data
        if space and space.type == 'VIEW_3D' and space.shading.type in ('SOLID', 'WIREFRAME'):
            space.shading.type = 'MATERIAL'
        notify.info("Paint black over bad projection to erase it (X swaps to white to bring it back)")
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_erase_done(bpy.types.Operator):
    """Stop erasing: back to Object Mode (what you erased stays erased until you Apply or Remove the edit)"""
    bl_idname = "rextools3.view_edit_erase_done"
    bl_label = "Done Erasing"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.mode == 'PAINT_TEXTURE'

    def execute(self, context):
        obj = context.active_object
        bpy.ops.object.mode_set(mode='OBJECT')
        _set_active_nodes(obj, keep=False)
        if _saved_paint:
            ip = context.scene.tool_settings.image_paint
            ups = ip.unified_paint_settings
            ip.mode = _saved_paint["mode"]
            try:
                ip.canvas = _saved_paint["canvas"]
            except Exception:
                pass
            ups.use_unified_color = _saved_paint["unified"]
            ups.color = _saved_paint["color"]
            ups.secondary_color = _saved_paint["secondary"]
            ip.use_occlude = _saved_paint["occlude"]
            ip.use_backface_culling = _saved_paint["cull"]
            _saved_paint.clear()
        return {'FINISHED'}


class REXTOOLS3_OT_view_edit_erase_reset(bpy.types.Operator):
    """Bring back everything you erased from the edit"""
    bl_idname = "rextools3.view_edit_erase_reset"
    bl_label = "Restore Erased"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = _edit_object(context)
        return obj is not None and any(edit_layer.get_keep(n) for n in edit_layer.layers_of(obj))

    def execute(self, context):
        obj = _edit_object(context)
        for name in edit_layer.layers_of(obj):
            img = edit_layer.get_keep(name)
            if img is not None:
                edit_layer.reset_keep(img)
        return {'FINISHED'}
