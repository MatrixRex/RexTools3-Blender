import importlib
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import bpy
import numpy as np

if bpy.data.filepath:
    raise RuntimeError("Run this test in a separate factory-startup Blender process")
PREFIX = type(bpy.context.scene.rex_export_settings).__module__.rsplit('.', 1)[0] + '.core'
flatten = importlib.import_module(PREFIX + '.texture_flatten')
export = importlib.import_module(PREFIX + '.texture_flatten_export')
window = bpy.context.window
original_scene = window.scene
scene = bpy.data.scenes.new('RexportFlattenVerification')
window.scene = scene
created_objects, created_meshes, created_materials = [], [], []
passed = []


def image_values(path, color=False):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        image.colorspace_settings.name = 'sRGB' if color else 'Non-Color'
        pixels = np.empty(len(image.pixels), np.float32)
        image.pixels.foreach_get(pixels)
        if color:
            pixels = np.where(pixels <= 0.04045, pixels / 12.92, ((pixels + 0.055) / 1.055) ** 2.4)
        return pixels.reshape(image.size[1], image.size[0], 4).copy()
    finally:
        bpy.data.images.remove(image)


def links(material):
    return [(link.from_node.name, link.from_socket.identifier, link.to_node.name, link.to_socket.identifier)
            for link in material.node_tree.links]


def report_close(value, expected, tolerance=0.012):
    assert np.allclose(value, expected, atol=tolerance), (value, expected)


try:
    mesh = bpy.data.meshes.new('RexportTestMesh')
    created_meshes.append(mesh)
    mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
    uv = mesh.uv_layers.new(name='ExportUV')
    for point, coord in zip(uv.data, [(0, 0), (1, 0), (1, 1), (0, 1)]):
        point.uv = coord
    obj = bpy.data.objects.new('FlattenCheck', mesh)
    created_objects.append(obj)
    scene.collection.objects.link(obj)
    other = bpy.data.objects.new('SharedMeshCheck', mesh)
    created_objects.append(other)
    scene.collection.objects.link(other)
    other.location.x = 5
    material = bpy.data.materials.new('FlattenCheckMaterial')
    created_materials.append(material)
    material.use_nodes = True
    mesh.materials.append(material)
    nt = material.node_tree
    shader = nt.nodes.get('Principled BSDF')
    mix = nt.nodes.new('ShaderNodeMixRGB')
    mix.blend_type = 'MULTIPLY'
    mix.inputs[0].default_value = 1
    mix.inputs[1].default_value = (0.8, 0.4, 0.2, 1)
    mix.inputs[2].default_value = (0.5, 1, 1, 1)
    nt.links.new(mix.outputs[0], shader.inputs['Base Color'])
    roughness = nt.nodes.new('ShaderNodeMath')
    roughness.operation = 'ADD'
    roughness.inputs[0].default_value = 0.1
    roughness.inputs[1].default_value = 0.2
    nt.links.new(roughness.outputs[0], shader.inputs['Roughness'])
    alpha = nt.nodes.new('ShaderNodeValue')
    alpha.outputs[0].default_value = 0.75
    nt.links.new(alpha.outputs[0], shader.inputs['Alpha'])
    normal = nt.nodes.new('ShaderNodeNormalMap')
    nt.links.new(normal.outputs['Normal'], shader.inputs['Normal'])
    emission = nt.nodes.new('ShaderNodeRGB')
    emission.outputs[0].default_value = (2, 1, 0.25, 1)
    nt.links.new(emission.outputs[0], shader.inputs['Emission Color'])
    strength = nt.nodes.new('ShaderNodeValue')
    strength.outputs[0].default_value = 3
    nt.links.new(strength.outputs[0], shader.inputs['Emission Strength'])
    mesh.materials.append(None)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    scene.render.engine = 'BLENDER_EEVEE'
    scene.cycles.samples = 37
    scene.render.bake.margin = 23
    settings = SimpleNamespace(texture_flatten_resolution='32', texture_flatten_samples=1,
                               texture_dilate=False, texture_conflict='REPLACE', texture_copy_path='')
    original_links = links(material)
    original_nodes = len(nt.nodes)
    original_counts = (len(bpy.data.materials), len(bpy.data.images))
    with tempfile.TemporaryDirectory(prefix='check_') as directory:
        maps = flatten.bake_material(bpy.context, obj, material, directory, 'Check', settings)
        outputs = {channel: path for channel, path, size in maps}
        assert set(outputs) == {'Base Color', 'Roughness', 'Alpha', 'Normal', 'Emission'}
        report_close(image_values(outputs['Base Color'], True)[16, 16, :3], (0.4, 0.4, 0.2))
        report_close(image_values(outputs['Roughness'])[16, 16, :3], (0.3, 0.3, 0.3))
        report_close(image_values(outputs['Alpha'])[16, 16, :3], (0.75, 0.75, 0.75))
        report_close(image_values(outputs['Normal'])[16, 16, :3], (0.5, 0.5, 1))
        report_close(image_values(outputs['Emission'])[16, 16, :3], (6, 3, 0.75), 0.02)
        passed.append('Evaluated color, roughness, alpha, tangent normal and HDR emission strength')
        assert obj.material_slots[0].link == 'DATA' and obj.material_slots[0].material == material
        assert obj.material_slots[1].material is None and other.material_slots[0].material == material
        assert original_links == links(material) and len(nt.nodes) == original_nodes
        assert (len(bpy.data.materials), len(bpy.data.images)) == original_counts
        assert scene.render.engine == 'BLENDER_EEVEE' and scene.cycles.samples == 37 and scene.render.bake.margin == 23
        assert bpy.context.active_object == obj and obj.select_get() and not other.select_get()
        passed.append('Restored shared mesh, null slots, source graph, selection, settings and datablocks')
        source = outputs['Base Color']
        destination = os.path.join(directory, 'Existing.png')
        export._write(source, destination)
        assert export._target_path(source, destination, 'REPLACE') == (None, 'unchanged')
        Path(destination).write_bytes(b'previous output')
        assert export._target_path(source, destination, 'SKIP') == (None, 'kept')
        version, status = export._target_path(source, destination, 'VERSION')
        assert version.endswith('_v002.png')
        export._write(source, version)
        assert export._target_path(source, destination, 'VERSION') == (None, 'unchanged')
        assert export._target_path(source, destination, 'REPLACE')[0] == destination
        passed.append('Replace, Skip, versioned output and unchanged-file detection')
        groups = {'Check': {'objects': [obj], 'settings': settings}}
        settings.texture_copy_path = directory
        planned = export.jobs(bpy.context, settings, groups)
        assert len(planned) == 1
        assert planned[0][3] == obj.name
        passed.append('Export target resolution and deterministic filenames')
        # two objects with their own UV halves share one material: one map, each half from its own object
        shared = bpy.data.materials.new('SharedCheckMaterial')
        created_materials.append(shared)
        shared.use_nodes = True
        info = shared.node_tree.nodes.new('ShaderNodeObjectInfo')
        shared.node_tree.links.new(info.outputs['Color'],
                                   shared.node_tree.nodes['Principled BSDF'].inputs['Base Color'])
        halves = []
        for name, low, high, colour in (('LeftHalf', 0.0, 0.5, (1, 0, 0, 1)), ('RightHalf', 0.5, 1.0, (0, 1, 0, 1))):
            half = mesh.copy()
            created_meshes.append(half)
            half.materials.clear()
            half.materials.append(shared)
            for point, coord in zip(half.uv_layers[0].data, [(low, 0), (high, 0), (high, 1), (low, 1)]):
                point.uv = coord
            part = bpy.data.objects.new(name, half)
            part.color = colour
            created_objects.append(part)
            scene.collection.objects.link(part)
            halves.append(part)
        bpy.context.view_layer.update()
        both = export.jobs(bpy.context, settings, {'A': {'objects': [halves[0]], 'settings': settings},
                                                   'B': {'objects': [halves[1]], 'settings': settings}})
        assert len(both) == 1 and both[0][3] == shared.name and both[0][0] == halves
        shared_maps = flatten.bake_material(bpy.context, halves, shared, directory, 'Shared', settings)
        pixels = image_values(shared_maps[0][1], True)
        report_close(pixels[16, 8, :3], (1, 0, 0))
        report_close(pixels[16, 24, :3], (0, 1, 0))
        assert all(part.material_slots[0].material == shared and part.material_slots[0].link == 'DATA'
                   for part in halves)
        passed.append('Objects sharing a material bake into one map')
        original_counts = (len(bpy.data.materials), len(bpy.data.images))
        bpy.context.view_layer.objects.active = obj
        output = nt.nodes.get('Material Output')
        nt.links.new(mix.outputs[0], output.inputs['Surface'])
        assert flatten.principled(material) == shader
        nt.links.new(shader.outputs[0], output.inputs['Surface'])
        assert set(original_links) == set(links(material))
        original_links = links(material)
        passed.append('Single Principled inputs resolve while the material previews a color output')
        obj.material_slots[0].link = 'OBJECT'
        bpy.ops.object.mode_set(mode='EDIT')
        flatten.bake_material(bpy.context, obj, material, directory, 'EditMode', settings)
        assert obj.mode == 'EDIT' and obj.material_slots[0].link == 'OBJECT'
        assert obj.material_slots[0].material == material and other.material_slots[0].material == material
        bpy.ops.object.mode_set(mode='OBJECT')
        obj.material_slots[0].link = 'DATA'
        passed.append('Edit Mode and object-linked material overrides restore correctly')
        original_bpy = flatten.bpy
        try:
            def cancel(**kwargs):
                return {'CANCELLED'}
            flatten.bpy = SimpleNamespace(data=bpy.data, ops=SimpleNamespace(object=SimpleNamespace(
                bake=cancel, mode_set=bpy.ops.object.mode_set)))
            try:
                flatten.bake_material(bpy.context, obj, material, directory, 'Failure', settings)
                raise AssertionError('Cancelled bake was accepted')
            except RuntimeError as error:
                assert 'Bake cancelled' in str(error)
        finally:
            flatten.bpy = original_bpy
        assert obj.material_slots[0].material == material and obj.material_slots[0].link == 'DATA'
        assert original_links == links(material)
        assert (len(bpy.data.materials), len(bpy.data.images)) == original_counts
        assert scene.render.engine == 'BLENDER_EEVEE' and scene.cycles.samples == 37
        passed.append('Cancelled bake restores scene and removes temporary data')
    result = {'passed': passed}
finally:
    if bpy.context.active_object and bpy.context.active_object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    window.scene = original_scene
    for obj in created_objects:
        bpy.data.objects.remove(obj, do_unlink=True)
    for mesh in created_meshes:
        bpy.data.meshes.remove(mesh)
    for material in created_materials:
        bpy.data.materials.remove(material)
    bpy.data.scenes.remove(scene)

print("FLATTEN_TESTS_PASSED", result)
