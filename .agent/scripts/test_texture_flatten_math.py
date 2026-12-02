"""Math Mode against a 1-sample bake, in the test Blender:

    python .agent/scripts/blender_test.py run .agent/scripts/test_texture_flatten_math.py --timeout 300
"""
import importlib
import tempfile
from types import SimpleNamespace

import numpy as np
import OpenImageIO as oiio

flatten = importlib.import_module(ADDON.__name__ + '.core.texture_flatten')
math_mode = importlib.import_module(ADDON.__name__ + '.core.texture_flatten_math')
OUT = tempfile.mkdtemp(prefix='flatten_math_')
N = 64
assert bpy.context.scene.rex_export_settings.texture_flatten_math, "Math Mode must default to on"


def texture(name, size=N, space='sRGB', alpha=1.0, seed=0):
    image = bpy.data.images.new(name, size, size, alpha=True)
    image.colorspace_settings.name = space
    pixels = np.random.default_rng(seed).random((size, size, 4), np.float32)
    pixels[..., 3] = alpha
    image.pixels.foreach_set(pixels.ravel())
    image.pack()
    return image


def read(path):
    source = oiio.ImageInput.open(path)
    pixels = source.read_image(format=oiio.FLOAT)
    source.close()
    return pixels


bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete()
bpy.ops.mesh.primitive_plane_add()
obj = bpy.context.object
base, other = texture('base'), texture('other', seed=1)
data, big = texture('data', space='Non-Color', seed=2), texture('big', size=N * 2, seed=3)
clear = texture('clear', alpha=0.5, seed=4)


def build(graph):
    material = bpy.data.materials.new('MathCheck')
    material.use_nodes = True
    obj.data.materials.clear()
    obj.data.materials.append(material)
    tree = material.node_tree
    shader = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')

    def add(kind, **values):
        node = tree.nodes.new(kind)
        for key, value in values.items():
            setattr(node, key, value)
        return node

    # Nearest texel: a bake samples a hair off the texel centre, so Linear lets a little of the neighbouring texels in,
    # which these random textures turn into large differences after a subtract or divide near black.
    def tex(image, interpolation='Closest'):
        return add('ShaderNodeTexImage', image=image, interpolation=interpolation)

    def mix(blend, a, b, factor=1.0):
        node = add('ShaderNodeMix', data_type='RGBA', blend_type=blend)
        sockets = {s.identifier: s for s in node.inputs}
        sockets['Factor_Float'].default_value = factor
        for key, value in (('A_Color', a), ('B_Color', b)):
            if isinstance(value, bpy.types.NodeSocket):
                tree.links.new(value, sockets[key])
            else:
                sockets[key].default_value = (*value, 1.0)
        return next(s for s in node.outputs if s.identifier == 'Result_Color')

    graph(tree, shader, add, tex, mix)
    return material


def run(name, graph, expect_math, resolution='SOURCE', tolerance=1.5 / 255):
    material = build(graph)
    outputs = {}
    for mode in (True, False):
        settings = SimpleNamespace(texture_flatten_resolution=resolution, texture_flatten_samples=1,
                                   texture_flatten_math=mode)
        directory = tempfile.mkdtemp(dir=OUT)
        outputs[mode] = {c: (path, size) for c, path, size in
                         flatten.bake_material(bpy.context, obj, material, directory, 'm', settings)}
    shader = flatten.principled(material)
    used = []
    for channel, (path, size) in outputs[True].items():
        try:
            math_mode.flatten(shader, channel, size, obj.data.uv_layers.active.name,
                              f"{OUT}/probe.{'exr' if channel == 'Emission' else 'png'}", {})
            used.append(channel)
        except math_mode.Unsupported:
            pass
        a, b = read(path), read(outputs[False][channel][0])
        assert a.shape == b.shape, (name, channel, a.shape, b.shape)
        difference = np.abs(a - b).max()
        say(f"{name} {channel} {'math' if channel in used else 'bake'} diff {difference * 255:.2f}/255")
        assert difference <= tolerance, (name, channel, difference)
    assert sorted(used) == sorted(expect_math), (name, used)
    bpy.data.materials.remove(material)


def linked(socket_name, make):
    def graph(tree, shader, add, tex, mix):
        tree.links.new(make(tree, add, tex, mix), shader.inputs[socket_name])
    return graph


for blend in ('MIX', 'MULTIPLY', 'ADD', 'SUBTRACT', 'LIGHTEN', 'DARKEN', 'DIFFERENCE', 'DIVIDE', 'SCREEN', 'OVERLAY'):
    run(blend, linked('Base Color', lambda tree, add, tex, mix: mix(
        blend, tex(base).outputs['Color'], tex(other).outputs['Color'], 0.6)), ['Base Color'])

run('ao then lighten', linked('Base Color', lambda tree, add, tex, mix: mix(
    'LIGHTEN', mix('MULTIPLY', tex(base).outputs['Color'], tex(data).outputs['Color']), (0.08, 0.05, 0.2))),
    ['Base Color'])


def packed(tree, shader, add, tex, mix):
    orm = tex(data)
    split = add('ShaderNodeSeparateColor')
    tree.links.new(orm.outputs['Color'], split.inputs[0])
    scale = add('ShaderNodeMath', operation='MULTIPLY')
    scale.inputs[1].default_value = 0.7
    tree.links.new(split.outputs[1], scale.inputs[0])
    tree.links.new(scale.outputs[0], shader.inputs['Roughness'])
    tree.links.new(split.outputs[2], shader.inputs['Metallic'])
    tree.links.new(tex(base).outputs['Color'], shader.inputs['Alpha'])
    invert = add('ShaderNodeInvert')
    tree.links.new(tex(other).outputs['Color'], invert.inputs['Color'])
    tree.links.new(invert.outputs[0], shader.inputs['Emission Color'])
    shader.inputs['Emission Strength'].default_value = 3.0


run('packed', packed, ['Base Color', 'Roughness', 'Metallic', 'Alpha', 'Emission'], tolerance=1.5 / 255)

run('upscale', linked('Base Color', lambda *a: a[2](base, 'Linear').outputs['Color']), ['Base Color'], resolution='512',
    tolerance=3 / 255)
run('transparent colour', linked('Base Color', lambda *a: a[2](clear).outputs['Color']), [])
run('texture alpha', linked('Alpha', lambda *a: a[2](clear).outputs['Alpha']), ['Base Color', 'Alpha'])
run('procedural', linked('Base Color', lambda tree, add, *a: add('ShaderNodeTexChecker').outputs['Color']), [])


def mapped(tree, shader, add, tex, mix):
    node = tex(base)
    mapping = add('ShaderNodeMapping')
    tree.links.new(add('ShaderNodeTexCoord').outputs['UV'], mapping.inputs['Vector'])
    tree.links.new(mapping.outputs[0], node.inputs['Vector'])
    tree.links.new(node.outputs['Color'], shader.inputs['Base Color'])


run('mapping node', mapped, [])


def halved(tree, shader, add, tex, mix):
    tree.links.new(mix('MULTIPLY', tex(big).outputs['Color'], tex(base).outputs['Color']), shader.inputs['Base Color'])


# a 1-sample bake skips source texels when shrinking, so only the size is comparable here
run('downscale', halved, ['Base Color'], resolution='32', tolerance=1.0)
say('MATH_TESTS_PASSED')
