"""Edit a humanoid control's custom bone shape in place: the widget mesh is shown over the bone."""

import json
import bpy
from mathutils import Matrix

from .humanoid_shapes import WIDGETS_NAME

STATE_KEY = 'rex_shape_edit'
BOX = [(x, y, z) for x in (-1, 1) for y in (-0.5, 0.5) for z in (-1, 1)]
BOX_EDGES = [(i, j) for i in range(8) for j in range(i + 1, 8)
             if sum(a != b for a, b in zip(BOX[i], BOX[j])) == 1]


def state(scene):
    """Return the running edit as {'armature', 'bone', 'widget'} or None when it is stale or absent."""
    try:
        data = json.loads(scene.get(STATE_KEY, ''))
    except ValueError:
        return None
    if bpy.data.objects.get(data.get('widget')) is None or bpy.data.objects.get(data.get('armature')) is None:
        return None
    return data


def shape_users(widget):
    return sum(1 for ob in bpy.data.objects if ob.type == 'ARMATURE'
               for pb in ob.pose.bones if pb.custom_shape == widget)


def active_pose_bone(obj):
    bone = obj.data.bones.active if obj and obj.type == 'ARMATURE' else None
    return obj.pose.bones.get(bone.name) if bone else None


def widget_matrix(obj, pb):
    """World matrix that places the widget exactly where Blender draws the bone's custom shape."""
    source = pb.custom_shape_transform or pb
    scale = [c * (pb.bone.length if pb.use_custom_shape_bone_size else 1.0) for c in pb.custom_shape_scale_xyz]
    offset = Matrix.Translation(pb.custom_shape_translation) @ pb.custom_shape_rotation_euler.to_matrix().to_4x4()
    return (obj.matrix_world @ source.matrix).normalized() @ offset @ Matrix.Diagonal((*scale, 1.0))


def _widget_collection(scene):
    collection = bpy.data.collections.get(WIDGETS_NAME)
    if collection is None:
        collection = bpy.data.collections.new(WIDGETS_NAME)
        collection.hide_render = True
    if collection.name not in scene.collection.children:
        scene.collection.children.link(collection)
    return collection


def _own_widget(context, pb):
    """A widget used by this bone alone: a copy of the shared one, or a new box when it has none."""
    old = pb.custom_shape
    name = 'REX_Shape_' + pb.name
    if old is not None:
        mesh = old.data.copy()
        mesh.name = name
    else:
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(BOX, BOX_EDGES, [])
        mesh.update()
        pb.use_custom_shape_bone_size = False
        pb.custom_shape_scale_xyz = (max(pb.bone.length * 0.5, 0.01),) * 3
    widget = bpy.data.objects.new(name, mesh)
    _widget_collection(context.scene).objects.link(widget)
    widget.hide_render = True
    pb.custom_shape = widget
    return widget


def _make_visible(context, widget):
    stack = [context.view_layer.layer_collection]
    while stack:
        layer = stack.pop()
        if widget.name in layer.collection.objects:
            layer.exclude = False
            layer.hide_viewport = False
        stack.extend(layer.children)
    widget.hide_viewport = False
    widget.hide_set(False)


def begin(context, unique=True):
    """Show the active bone's shape over the bone and enter mesh Edit Mode on it."""
    obj = context.active_object
    pb = active_pose_bone(obj)
    if pb is None:
        raise ValueError('Select a bone in Pose Mode first')
    widget = pb.custom_shape
    if widget is None or (unique and shape_users(widget) > 1):
        widget = _own_widget(context, pb)
    if widget.type != 'MESH':
        raise ValueError('Only mesh bone shapes can be edited')
    _make_visible(context, widget)
    widget.display_type = 'WIRE'
    widget.show_in_front = True
    widget.matrix_world = widget_matrix(obj, pb)
    context.scene[STATE_KEY] = json.dumps({'armature': obj.name, 'bone': pb.name, 'widget': widget.name})
    bpy.ops.object.mode_set(mode='OBJECT')
    for other in context.view_layer.objects:
        other.select_set(False)
    widget.select_set(True)
    context.view_layer.objects.active = widget
    bpy.ops.object.mode_set(mode='EDIT')
    return widget


def finish(context):
    """Leave Edit Mode, put the widget away and return to the armature in Pose Mode."""
    data = state(context.scene)
    if data is None:
        context.scene.pop(STATE_KEY, None)
        raise ValueError('No shape edit in progress')
    widget, obj = bpy.data.objects[data['widget']], bpy.data.objects[data['armature']]
    if context.active_object is not None and context.active_object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    widget.matrix_world = Matrix.Identity(4)
    widget.show_in_front = False
    widget.hide_set(True)
    del context.scene[STATE_KEY]
    for other in context.view_layer.objects:
        other.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='POSE')
    bone = obj.data.bones.get(data['bone'])
    if bone:
        obj.data.bones.active = bone
        if hasattr(bone, 'select'):
            bone.select = True
    return widget
