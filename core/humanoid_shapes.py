"""Wire widgets shared by the humanoid maker; never create extra armature bones."""

import math
import bpy

from .theme import Theme
from .humanoid_shape_data import SHAPES

WIDGETS_NAME = 'Rex Humanoid Widgets'


def _link(collection, mesh):
    obj = bpy.data.objects.new(mesh.name, mesh)
    collection.objects.link(obj)
    obj.hide_render = True
    obj.hide_set(True)
    return obj


def make_widgets(scene):
    collection = bpy.data.collections.new(WIDGETS_NAME)
    scene.collection.children.link(collection)
    collection.hide_render = True
    shapes = {}
    for kind in ('ring', 'box', 'diamond'):
        mesh = bpy.data.meshes.new('REX_Widget_' + kind)
        if kind == 'ring':
            vertices = [(math.cos(i * math.tau / 32), 0, math.sin(i * math.tau / 32)) for i in range(32)]
            edges = [(i, (i + 1) % 32) for i in range(32)]
        elif kind == 'box':
            vertices = [(x, y, z) for x in (-1, 1) for y in (-0.5, 0.5) for z in (-1, 1)]
            edges = [(i, j) for i in range(8) for j in range(i + 1, 8)
                     if sum(a != b for a, b in zip(vertices[i], vertices[j])) == 1]
        else:
            vertices = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]
            edges = [(i, j) for i in range(6) for j in range(i + 1, 6) if i // 2 != j // 2]
        mesh.from_pydata(vertices, edges, [])
        mesh.update()
        shapes[kind] = _link(collection, mesh)
    for kind, data in SHAPES.items():
        mesh = bpy.data.meshes.new('REX_Widget_' + kind)
        mesh.from_pydata(data['verts'], data['edges'], [])
        mesh.update()
        shapes[kind] = _link(collection, mesh)
    return collection, shapes


def decorate(pb, widget, size, side=''):
    # Respect hand-authored visuals on original bones.
    if pb.custom_shape is None or pb.custom_shape == widget:
        pb.custom_shape = widget
        pb.use_custom_shape_bone_size = False
        pb.custom_shape_scale_xyz = (size,) * 3
    if hasattr(pb, 'color'):
        pb.color.palette = 'CUSTOM'
        color = Theme.COLOR_INFO if side == 'l' else Theme.COLOR_WARNING if side == 'r' else Theme.COLOR_SUCCESS
        pb.color.custom.normal = color[:3]
        pb.color.custom.select = Theme.COLOR_TEXT[:3]
        pb.color.custom.active = Theme.COLOR_SUCCESS[:3]


def remove_widgets(collection):
    for obj in list(collection.objects):
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    bpy.data.collections.remove(collection)
