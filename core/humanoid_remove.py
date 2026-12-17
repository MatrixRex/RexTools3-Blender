"""Remove the humanoid controllers so the armature can be built again.

Deletes the control and helper bones, constraints and their drivers, the IK/FK blend properties and
the keys written for them, the Rex bone collections and the default widget shapes. Original bones,
their weights, hierarchy and FK animation stay as they are. Widget objects made by "Edit Shape"
(REX_Shape_*) are kept, because they may hold hand-made work.
"""

import json
import bpy

from .humanoid_map import TAG, DEFORM, CONTROLS, HELPERS, blend_key
from .humanoid_fingers import CONSTRAINT
from .action_fcurves import get_fcurves

CONTROL_PREFIXES = ('REX_IK_', 'REX_POLE_', 'REX_IKR_', 'REX_FINGERS_')
OWN_SHAPES = ('REX_Widget_', 'REX_Shape_')


def _drop_constraint(obj, bone, name):
    pb = obj.pose.bones.get(bone)
    con = pb.constraints.get(name) if pb and name else None
    if con is None:
        return
    try:
        con.driver_remove('influence')
    except (TypeError, RuntimeError):
        pass
    pb.constraints.remove(con)


def drop_keys(obj, names, props):
    """Delete f-curves for removed bones and blend properties from every action of this object."""
    slot_id = 'OB' + obj.name
    prefixes = tuple(f'pose.bones["{n}"]' for n in names) + tuple('["' + p + '"]' for p in props)
    removed = 0
    for action in bpy.data.actions:
        for slot in getattr(action, 'slots', []):
            if slot.identifier != slot_id:
                continue
            curves = get_fcurves(action, slot)
            for fc in [fc for fc in (curves or []) if fc.data_path.startswith(prefixes)]:
                curves.remove(fc)
                removed += 1
    return removed


def remove_rig(context, obj):
    if not obj or obj.type != 'ARMATURE' or TAG not in obj:
        raise ValueError('This armature has no Rex humanoid controllers')
    if obj.mode not in {'OBJECT', 'POSE'}:
        raise ValueError('Leave Edit Mode first')
    data = json.loads(obj[TAG])
    limbs = data.get('limbs', {})
    old_mode = obj.mode
    controls = []
    for limb in limbs.values():
        controls += [limb.get(k) for k in ('target', 'pole', 'helper')]
        if 'fingers' in limb:
            controls.append(limb['fingers']['control'])
    controls = [n for n in controls if n]
    controls += [b.name for b in obj.data.bones if b.name.startswith(CONTROL_PREFIXES) and b.name not in controls]
    # Constraints first: drivers must go before their constraints.
    for limb in limbs.values():
        _drop_constraint(obj, limb['bones'][1], limb.get('ik_constraint'))
        _drop_constraint(obj, limb['bones'][1], limb.get('bend_constraint'))
        _drop_constraint(obj, limb['bones'][2], limb.get('rotation_constraint'))
        for chain in limb.get('fingers', {}).get('chains', []):
            for name in chain['bones']:
                _drop_constraint(obj, name, chain.get('constraint', CONSTRAINT))
    props = [blend_key(k) for k in limbs]
    keys = drop_keys(obj, controls, props)
    for prop in props:
        if prop in obj:
            del obj[prop]
    # Original bones: unhidden again, default look (only where the shape is one of ours).
    for limb in limbs.values():
        for name in limb['bones']:
            if name in obj.data.bones:
                obj.data.bones[name].hide = False
    for pb in obj.pose.bones:
        if pb.custom_shape is not None and pb.custom_shape.name.startswith(OWN_SHAPES):
            pb.custom_shape = None
            pb.custom_shape_scale_xyz = (1.0, 1.0, 1.0)
            pb.custom_shape_translation = (0.0, 0.0, 0.0)
            pb.use_custom_shape_bone_size = True
            if hasattr(pb, 'color'):
                pb.color.palette = 'DEFAULT'
    # Control bones can only be deleted in edit mode.
    bpy.ops.object.mode_set(mode='EDIT')
    try:
        for name in controls:
            bone = obj.data.edit_bones.get(name)
            if bone:
                obj.data.edit_bones.remove(bone)
    finally:
        bpy.ops.object.mode_set(mode=old_mode)
    for name in (DEFORM, CONTROLS, HELPERS):
        collection = obj.data.collections.get(name)
        if collection:
            obj.data.collections.remove(collection)
    kept = 0
    widgets = bpy.data.collections.get(data.get('widgets', ''))
    if widgets:
        for shape in list(widgets.objects):
            if shape.name.startswith('REX_Widget_') and shape.users <= 1:
                mesh = shape.data
                bpy.data.objects.remove(shape, do_unlink=True)
                if mesh.users == 0:
                    bpy.data.meshes.remove(mesh)
        kept = len(widgets.objects)
        if not kept:
            bpy.data.collections.remove(widgets)
    del obj[TAG]
    obj.update_tag()
    context.view_layer.update()
    return {'bones_removed': len(controls), 'keys_removed': keys, 'shapes_kept': kept}
