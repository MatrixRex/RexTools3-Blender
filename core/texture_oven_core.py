import os
import bpy
from . import notify

# Map id -> (Cycles bake type, file suffix, Easy PBR input, colorspace, neutral fill)
BAKE_MAPS = {
    'ALBEDO': ('DIFFUSE', "Albedo", 'Base Color', 'sRGB', (0.0, 0.0, 0.0, 1.0)),
    'AO':     ('AO', "AO", 'AO', 'Non-Color', (1.0, 1.0, 1.0, 1.0)),
    'NORMAL': ('NORMAL', "Normal", 'Normal', 'Non-Color', (0.5, 0.5, 1.0, 1.0)),
}
# Bake order matters only for readability of progress messages
BAKE_ORDER = ('ALBEDO', 'AO', 'NORMAL')

BAKE_NODE_NAME = "OvenBakeTarget"


def resolve_output_dir(props):
    """Returns an absolute output folder, or None if none can be determined."""
    if props.save_directory:
        return bpy.path.abspath(props.save_directory)
    if bpy.data.filepath:
        return os.path.join(os.path.dirname(bpy.data.filepath), "textures")
    return None


def ensure_uvs(obj):
    """Smart-unwraps the target only when it has no UV map at all."""
    if obj.data.uv_layers:
        return
    notify.warning(f"No UV map on '{obj.name}', auto unwrapping with Smart UV Project")
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.uv.smart_project(island_margin=0.01)
    bpy.ops.object.mode_set(mode='OBJECT')


def setup_bake_material(obj):
    """Gives the target a single fresh Principled material to bake into."""
    mat_name = f"M_{obj.name}_Baked"
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(name=mat_name)
    mat.use_nodes = True

    nodes = mat.node_tree.nodes
    nodes.clear()
    principled = nodes.new('ShaderNodeBsdfPrincipled')
    principled.location = (0, 0)
    output = nodes.new('ShaderNodeOutputMaterial')
    output.location = (300, 0)
    mat.node_tree.links.new(principled.outputs['BSDF'], output.inputs['Surface'])

    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return mat


def _remove_images_at(path):
    """Drops images already loaded from this file so a rebake reloads fresh pixels."""
    target = os.path.normcase(os.path.abspath(path))
    for img in list(bpy.data.images):
        if img.filepath and os.path.normcase(os.path.abspath(bpy.path.abspath(img.filepath))) == target:
            bpy.data.images.remove(img)


def _new_bake_image(name, size, colorspace, fill):
    old = bpy.data.images.get(name)
    if old:
        bpy.data.images.remove(old)
    img = bpy.data.images.new(name=name, width=size, height=size, alpha=False)
    img.generated_color = fill
    img.colorspace_settings.name = colorspace
    return img


def _ensure_bakeable(obj, view_layer):
    """Bake fails on hidden objects, so unhide them. Returns an error string or None."""
    if obj.hide_viewport:
        return f"'{obj.name}' is disabled in viewports"
    if obj.name not in view_layer.objects:
        return f"'{obj.name}' is not in the current view layer"
    obj.hide_set(False, view_layer=view_layer)
    obj.hide_select = False
    return None


def bake_textures(context, props):
    """Bakes the chosen maps from source to target and saves them as PNGs.

    Returns {Easy PBR input name: (file path, colorspace)} or None on failure.
    """
    target_obj = props.target_object
    source_obj = props.source_object
    maps = [m for m in BAKE_ORDER if m in props.bake_maps]

    if not target_obj or not source_obj:
        notify.error("Target or Source object is missing!")
        return None
    if target_obj.type != 'MESH' or source_obj.type != 'MESH':
        notify.error("Target and Source must both be meshes!")
        return None
    if target_obj == source_obj:
        notify.error("Target and Source must be different objects!")
        return None
    if not maps:
        notify.error("Pick at least one map to bake!")
        return None

    out_dir = resolve_output_dir(props)
    if not out_dir:
        notify.error("Set an Output Folder or save the .blend file first!")
        return None
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        notify.error(f"Failed to create output folder: {e}")
        return None

    scene = context.scene
    view_layer = context.view_layer
    for obj in (target_obj, source_obj):
        err = _ensure_bakeable(obj, view_layer)
        if err:
            notify.error(err)
            return None

    bake = scene.render.bake
    original = {
        'active': view_layer.objects.active,
        'selected': list(context.selected_objects),
        'engine': scene.render.engine,
        'device': scene.cycles.device,
        'samples': scene.cycles.samples,
        'selected_to_active': bake.use_selected_to_active,
        'margin': bake.margin,
        'cage_extrusion': bake.cage_extrusion,
        'max_ray_distance': bake.max_ray_distance,
        'use_clear': bake.use_clear,
        'target': bake.target,
        'direct': bake.use_pass_direct,
        'indirect': bake.use_pass_indirect,
        'color': bake.use_pass_color,
    }

    size = int(props.resolution)
    results = {}
    bake_images = []

    try:
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        ensure_uvs(target_obj)
        mat = setup_bake_material(target_obj)
        nodes = mat.node_tree.nodes

        bake_node = nodes.new('ShaderNodeTexImage')
        bake_node.name = BAKE_NODE_NAME
        bake_node.location = (-400, 0)
        for node in nodes:
            node.select = False
        bake_node.select = True
        nodes.active = bake_node

        bpy.ops.object.select_all(action='DESELECT')
        source_obj.select_set(True)
        target_obj.select_set(True)
        view_layer.objects.active = target_obj

        scene.render.engine = 'CYCLES'
        scene.cycles.device = 'GPU'
        bake.use_selected_to_active = True
        bake.target = 'IMAGE_TEXTURES'
        bake.use_clear = True
        bake.margin = 4
        bake.cage_extrusion = props.cage_extrusion
        bake.max_ray_distance = props.max_ray_distance

        for map_id in maps:
            bake_type, suffix, input_name, colorspace, fill = BAKE_MAPS[map_id]
            img = _new_bake_image(f"{target_obj.name}_{suffix}", size, colorspace, fill)
            bake_images.append(img)
            bake_node.image = img

            if bake_type == 'DIFFUSE':
                bake.use_pass_direct = False
                bake.use_pass_indirect = False
                bake.use_pass_color = True
            scene.cycles.samples = props.ao_sample_count if bake_type == 'AO' else 1

            bpy.ops.object.bake(type=bake_type)

            path = os.path.join(out_dir, f"{target_obj.name}_{suffix}.png")
            _remove_images_at(path)
            img.filepath_raw = path
            img.file_format = 'PNG'
            img.save()
            results[input_name] = (path, colorspace)

        nodes.remove(bake_node)
        source_obj.hide_set(True, view_layer=view_layer)
        return results

    except Exception as e:
        notify.error(f"Bake failed: {e}")
        import traceback
        traceback.print_exc()
        return None

    finally:
        for img in bake_images:
            try:
                bpy.data.images.remove(img)
            except Exception:
                pass

        scene.render.engine = original['engine']
        scene.cycles.device = original['device']
        scene.cycles.samples = original['samples']
        bake.use_selected_to_active = original['selected_to_active']
        bake.margin = original['margin']
        bake.cage_extrusion = original['cage_extrusion']
        bake.max_ray_distance = original['max_ray_distance']
        bake.use_clear = original['use_clear']
        bake.target = original['target']
        bake.use_pass_direct = original['direct']
        bake.use_pass_indirect = original['indirect']
        bake.use_pass_color = original['color']

        bpy.ops.object.select_all(action='DESELECT')
        for obj in original['selected']:
            try:
                obj.select_set(True)
            except Exception:
                pass
        if original['active'] and original['active'].name in view_layer.objects:
            view_layer.objects.active = original['active']
