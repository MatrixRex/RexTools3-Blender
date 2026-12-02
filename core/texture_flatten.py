import contextlib
import os

import bpy
import numpy as np

from . import fast_png, texture_flatten_math


def principled(material):
    if not material or not material.use_nodes:
        raise ValueError("Material must use nodes")
    tree = material.node_tree
    output = tree.get_output_node('CYCLES')
    socket = output.inputs['Surface'] if output else None
    visited = set()
    while socket and socket.is_linked:
        node = socket.links[0].from_node
        if node in visited:
            break
        visited.add(node)
        if node.type == 'BSDF_PRINCIPLED':
            return node
        if node.type != 'REROUTE':
            break
        socket = node.inputs[0]
    candidates = [node for node in tree.nodes if node.type == 'BSDF_PRINCIPLED']
    if output and len(candidates) == 1:
        return candidates[0]
    raise ValueError(f"'{material.name}' must have one unambiguous Principled BSDF")


def channels(shader):
    result = ['Base Color']
    result.extend(name for name in ('Roughness', 'Metallic', 'Alpha', 'Normal')
                  if shader.inputs[name].is_linked)
    strength = shader.inputs['Emission Strength']
    color = shader.inputs.get('Emission Color') or shader.inputs.get('Emission')
    if strength.is_linked or (strength.default_value > 0 and
                             (color.is_linked or any(color.default_value[:3]))):
        result.append('Emission')
    return result


def resolution(shader, channel, setting):
    sizes = []
    visited = set()

    def visit_node(node):
        if node in visited:
            return
        visited.add(node)
        if node.type == 'TEX_IMAGE' and node.image:
            if node.image.source == 'TILED':
                raise ValueError("Flattening UDIM inputs is not supported; use ordinary Copy Textures")
            sizes.append(tuple(node.image.size))
        if node.type == 'GROUP' and node.node_tree:
            for child in node.node_tree.nodes:
                visit_node(child)
        for input_socket in node.inputs:
            for link in input_socket.links:
                visit_node(link.from_node)

    names = ('Emission Color', 'Emission Strength') if channel == 'Emission' else (channel,)
    for name in names:
        socket = shader.inputs.get(name)
        if socket:
            for link in socket.links:
                visit_node(link.from_node)
    if setting != 'SOURCE':
        return (int(setting), int(setting))
    return (max(1, max(size[0] for size in sizes)), max(1, max(size[1] for size in sizes))) if sizes else (1024, 1024)


@contextlib.contextmanager
def bake_state(context, objects, samples):
    scene = context.scene
    view_layer = context.view_layer
    active = view_layer.objects.active
    selected = list(context.selected_objects)
    mode = active.mode if active else 'OBJECT'
    engine = scene.render.engine
    saved_cycles = {key: getattr(scene.cycles, key) for key in ('samples', 'use_adaptive_sampling')}
    bake = scene.render.bake
    saved_bake = {key: getattr(bake, key) for key in
                  ('use_selected_to_active', 'use_clear', 'margin', 'margin_type', 'target')}
    states = [(obj, obj.hide_get(view_layer=view_layer), obj.hide_select, obj.hide_render) for obj in objects]
    try:
        if mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        for other in context.selected_objects:
            other.select_set(False)
        for obj in objects:
            obj.hide_set(False, view_layer=view_layer)
            obj.hide_select = False
            obj.hide_render = False
            obj.select_set(True)
        view_layer.objects.active = objects[0]
        scene.render.engine = 'CYCLES'
        scene.cycles.samples = samples
        scene.cycles.use_adaptive_sampling = False
        yield
    finally:
        scene.render.engine = engine
        for key, value in saved_cycles.items():
            setattr(scene.cycles, key, value)
        for key, value in saved_bake.items():
            setattr(bake, key, value)
        for other in context.selected_objects:
            other.select_set(False)
        for obj, hidden, hide_select, hide_render in states:
            obj.hide_set(hidden, view_layer=view_layer)
            obj.hide_select, obj.hide_render = hide_select, hide_render
        for other in selected:
            other.select_set(True)
        view_layer.objects.active = active
        if active and mode != 'OBJECT':
            bpy.ops.object.mode_set(mode=mode)


def _route(tree, shader, channel, emission):
    output = tree.get_output_node('CYCLES')
    if channel == 'Normal':
        tree.links.new(shader.outputs['BSDF'], output.inputs['Surface'])
        return
    source = shader.inputs['Emission Color' if channel == 'Emission' else channel]
    for socket in emission.inputs:
        for link in list(socket.links):
            tree.links.remove(link)
    emission.inputs['Color'].default_value = ((source.default_value,) * 3 + (1.0,)
                                              if source.type == 'VALUE' else source.default_value)
    emission.inputs['Strength'].default_value = 1.0
    if source.is_linked:
        tree.links.new(source.links[0].from_socket, emission.inputs['Color'])
    if channel == 'Emission':
        strength = shader.inputs['Emission Strength']
        emission.inputs['Strength'].default_value = strength.default_value
        if strength.is_linked:
            tree.links.new(strength.links[0].from_socket, emission.inputs['Strength'])
    tree.links.new(emission.outputs[0], output.inputs['Surface'])


def _map_path(directory, stem, channel):
    suffix = {'Base Color': 'color', 'Emission': 'emission'}.get(channel, channel.lower())
    return os.path.join(directory, f"{stem}_{suffix}.{'exr' if channel == 'Emission' else 'png'}")


def _math_maps(shader, maps, uv_name, directory, stem, settings):
    """The maps Math Mode can work out without baking, as {channel: result}."""
    results = {}
    cache = {}
    for channel in maps:
        try:
            size = resolution(shader, channel, settings.texture_flatten_resolution)
            path = _map_path(directory, stem, channel)
            texture_flatten_math.flatten(shader, channel, size, uv_name, path, cache)
            results[channel] = (channel, path, size)
        except texture_flatten_math.Unsupported as reason:
            print(f"[RexTools3] Baking {stem} {channel}: {reason}")
    return results


def bake_material(context, objects, material, directory, stem, settings):
    """Bake the material's maps from one object, or one set of maps from all the objects sharing it.
    With Math Mode on, only the maps it can't work out are baked.

    Several objects are baked with a 1 px margin, as a wider one could spill over a neighbour's texels; the caller pads the
    maps from all their UVs instead.
    """
    objects = list(objects) if isinstance(objects, (list, tuple)) else [objects]
    shader = principled(material)
    maps = channels(shader)
    uv_names = set()
    for obj in objects:
        uv = next((uv for uv in obj.data.uv_layers if uv.active_render), obj.data.uv_layers.active)
        if not uv:
            raise ValueError(f"'{obj.name}' has no UV map")
        if any(component < -0.00001 or component > 1.00001 for point in uv.data for component in point.uv):
            raise ValueError(f"'{obj.name}' needs a UV map inside 0–1 for flattening")
        uv_names.add(str(uv.name))
    # An empty name bakes each object's own render UV map.
    uv_name = uv_names.pop() if len(uv_names) == 1 else ''
    done = {}
    if getattr(settings, 'texture_flatten_math', False):
        done = _math_maps(shader, maps, uv_name, directory, stem, settings)
        if len(done) == len(maps):
            return [done[channel] for channel in maps]
    slots = [(obj, index, slot.link, slot.material)
             for obj in objects for index, slot in enumerate(obj.material_slots)]
    temporary = []
    images = []
    results = list(done.values())
    try:
        copied = material.copy()
        temporary.append(copied)
        tree = copied.node_tree
        shader = principled(copied)
        emission = tree.nodes.new('ShaderNodeEmission')
        target = tree.nodes.new('ShaderNodeTexImage')
        for node in tree.nodes:
            node.select = False
        target.select = True
        tree.nodes.active = target
        unused = bpy.data.materials.new('RexportUnusedBakeSlots')
        unused.use_nodes = True
        temporary.append(unused)
        unused_target = unused.node_tree.nodes.new('ShaderNodeTexImage')
        unused_target.image = bpy.data.images.new('RexportUnusedBakeTarget', width=1, height=1, alpha=False)
        images.append(unused_target.image)
        unused.node_tree.nodes.active = unused_target
        for obj, index, link, original in slots:
            slot = obj.material_slots[index]
            slot.link = 'OBJECT'
            slot.material = copied if original == material else unused
        with bake_state(context, objects, settings.texture_flatten_samples):
            for channel in maps:
                if channel in done:
                    continue
                hdr = channel == 'Emission'
                size = resolution(shader, channel, settings.texture_flatten_resolution)
                image = bpy.data.images.new('RexportFlattenTarget', width=size[0], height=size[1],
                                            alpha=False, float_buffer=hdr)
                images.append(image)
                image.colorspace_settings.name = 'sRGB' if channel == 'Base Color' else 'Non-Color'
                target.image = image
                tree.nodes.active = target
                _route(tree, shader, channel, emission)
                context.view_layer.update()
                status = bpy.ops.object.bake(type='NORMAL' if channel == 'Normal' else 'EMIT',
                                            normal_space='TANGENT', margin=8 if len(objects) == 1 else 1,
                                            margin_type='EXTEND',
                                            use_selected_to_active=False, use_clear=True,
                                            target='IMAGE_TEXTURES', save_mode='INTERNAL', uv_layer=uv_name)
                if 'FINISHED' not in status:
                    raise RuntimeError(f"Bake cancelled for {material.name}: {channel}")
                path = _map_path(directory, stem, channel)
                if hdr:
                    image.file_format = 'OPEN_EXR'
                    image.save(filepath=path, save_copy=True)
                else:
                    pixels = np.empty(size[0] * size[1] * image.channels, np.float32)
                    image.pixels.foreach_get(pixels)
                    fast_png.write_png_float(
                        path,
                        pixels.reshape(size[1], size[0], image.channels),
                        size,
                        linear_to_srgb=False,
                        srgb_chunk=(channel == 'Base Color'),
                        bottom_up=True,
                    )
                results.append((channel, path, size))
                target.image = None
                images.remove(image)
                bpy.data.images.remove(image)
        return results
    finally:
        for obj, index, link, original in slots:
            slot = obj.material_slots[index]
            slot.link = 'OBJECT'
            slot.material = original
            slot.link = link
        for mat in temporary:
            bpy.data.materials.remove(mat)
        for image in images:
            bpy.data.images.remove(image)
