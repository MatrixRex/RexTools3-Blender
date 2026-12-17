"""Agent entry point for minimal humanoid controllers.

Example (use the installed package prefix, including bl_ext if applicable)::

    from RexToolsBlender.core import humanoid_rig as rig
    mapping = rig.detect_mapping(armature)
    check = rig.validate_mapping(armature, mapping)  # JSON-serializable, read-only
    info = rig.build_rig(bpy.context, armature, mapping)
    rig.snap(bpy.context, armature, 'IK', limb='leg_l', keyframe=True)
    rig.bake(bpy.context, armature, 'IK', 1, 120)  # copied action; source retained

Mapping keys are listed in humanoid_map.ROLES. Empty optional roles are allowed.
build_rig adds exactly two bones per mapped limb. Original names, hierarchy,
rest matrices, weights and actions stay intact. info()/validate_mapping() return
structured results; mutating calls raise ValueError on unsupported input.
"""

import json
import bpy
from mathutils import Matrix, Vector

from .humanoid_map import (BODY, LIMBS, TAG, DEFORM, CONTROLS, HELPERS, blend_key,
                           control_names, detect_mapping, validate_mapping)
from . import humanoid_pose as pose
from . import humanoid_fingers as hands
from . import humanoid_orient as orient
from . import humanoid_bend as bend
from . import humanoid_sizes as sizes
from .humanoid_shapes import make_widgets, decorate, remove_widgets
from .humanoid_shape_data import SHAPES


def info(obj):
    """Return persistent, JSON-compatible controller names, mappings and limb settings."""
    if not obj or TAG not in obj:
        raise ValueError('Build Rex humanoid controllers first')
    data = json.loads(obj[TAG])
    for limb in data['limbs'].values():
        for name in limb['bones'] + [limb['target'], limb['pole']]:
            if name not in obj.pose.bones:
                raise ValueError(f'Rig bone missing or renamed: {name}')
        for owner, key in ((limb['bones'][1], 'ik_constraint'), (limb['bones'][2], 'rotation_constraint')):
            if limb[key] not in obj.pose.bones[owner].constraints:
                raise ValueError(f'Rig constraint missing: {limb[key]}')
        if 'helper' in limb and limb['helper'] not in obj.pose.bones:
            raise ValueError('Rig bone missing or renamed: ' + limb['helper'])
        if 'fingers' in limb:
            hands.check(obj, limb['fingers'])
    return data


def hide_helpers(obj, data, created=None):
    """Put the REX_IKR_* helper bones in a hidden bone collection (hidden in every mode).

    Also repairs rigs built before this existed. New collections are appended to ``created``
    so a failed build can remove them.
    """
    names = [l['helper'] for l in data['limbs'].values() if 'helper' in l and l['helper'] in obj.data.bones]
    if not names:
        return
    collection = obj.data.collections.get(HELPERS)
    if collection is None:
        collection = obj.data.collections.new(HELPERS)
        if created is not None:
            created.append(collection)
    for name in names:
        collection.assign(obj.data.bones[name])
        obj.data.bones[name].hide = True
    collection.is_visible = False
    if HELPERS not in data['collections']:
        data['collections'].append(HELPERS)


def _active(context, obj):
    if not obj or obj.type != 'ARMATURE' or context.active_object != obj or obj.mode not in {'OBJECT', 'POSE'}:
        raise ValueError('Make the armature active in Object or Pose Mode first')
    context.view_layer.update()


def _driver(constraint, obj, prop):
    driver = constraint.driver_add('influence').driver
    driver.type = 'SCRIPTED'
    var = driver.variables.new()
    var.name = 'blend'
    var.type = 'SINGLE_PROP'
    var.targets[0].id = obj
    var.targets[0].data_path = '["' + prop + '"]'
    driver.expression = 'blend'


def build_rig(context, obj, mapping=None, fingers=None, align=True, control_size=1.0):
    """Validate then build controllers in place, initially FK (IK influence zero).

    No active-action replacement, automatic baking, or destructive scene cleanup.
    Omitted mapping uses conservative detection. Explicit maps may omit limbs.
    ``fingers`` ({'arm_l': ['index_root', {'root': 'thumb_root', 'thumb': True}]}) adds one
    REX_FINGERS_<limb> curl controller per hand (scale Y: 1 open, 0.2 fist). Omitted fingers
    are detected from the hand's child bones; pass {} for none.
    ``align`` gives IK controls a clean frame (flat feet, palm hands) and adds one hidden
    REX_IKR_<limb> helper per limb that keeps the end bone's own orientation.
    Control shapes come from humanoid_shape_data; sizes are fractions of the character height
    (humanoid_sizes) times ``control_size``.
    """
    _active(context, obj)
    mapping = detect_mapping(obj) if mapping is None else mapping
    if fingers is None:
        full = {k: v for k, v in mapping.items() if v}
        fingers = {limb: e for limb, e in hands.detect_fingers(obj, full).items()
                   if all(full.get(r) for r in LIMBS[limb])}
    check = validate_mapping(obj, mapping, fingers)
    if not check['valid']:
        raise ValueError('; '.join(check['errors']))
    mapping = {k: v for k, v in mapping.items() if v}
    plans = {}
    for key in check['limbs']:
        if fingers.get(key):
            plans[key] = hands.plan(obj, mapping, key, hands.resolve(obj, mapping, key, fingers[key])[0])
    frames = {key: orient.limb_frame(obj, mapping, key, plans[key]['chains'] if key in plans else None)
              for key in check['limbs']} if align else {}
    straight = {key: bend.plan(obj, mapping, key, [mapping[r] for r in LIMBS[key]]) for key in check['limbs']}
    old_mode = obj.mode
    originals = list(obj.data.bones.keys())
    bases = {pb.name: pb.matrix_basis.copy() for pb in obj.pose.bones}
    current = pose.capture(obj, originals)
    # Keep rollback data in memory; failed builds must leave the source usable.
    visuals = {pb.name: (pb.custom_shape, pb.use_custom_shape_bone_size,
                        tuple(pb.custom_shape_scale_xyz), pb.color.palette,
                        tuple(pb.color.custom.normal), tuple(pb.color.custom.select),
                        tuple(pb.color.custom.active)) for pb in obj.pose.bones}
    created, constraints, collections = [], [], []
    widgets = None
    old_in_front = obj.show_in_front
    data = {'schema': 1, 'mapping': mapping, 'limbs': {}, 'collections': [DEFORM, CONTROLS]}
    try:
        if obj.mode != 'EDIT':
            bpy.ops.object.mode_set(mode='EDIT')
        for key in check['limbs']:
            names = [mapping[r] for r in LIMBS[key]]
            upper, lower, end = (obj.data.edit_bones[n] for n in names)
            distance = upper.length + lower.length
            rest = {n: obj.data.bones[n].matrix_local.copy() for n in names}
            # Bend-plane fallback lies on the upper bone's local X axis for straight limbs.
            # Nearly straight limbs get an anatomical direction instead (humanoid_bend).
            fallback = straight[key]['fallback'] if straight[key] else (1.0, 0.0, 0.0)
            target_name, pole_name = control_names(key)
            target = obj.data.edit_bones.new(target_name)
            created.append(target.name)
            if key in frames:
                aligned = frames[key].to_4x4()
                aligned.translation = end.head.copy()
                target.tail = Vector((0.0, max(end.length * 0.6, distance * 0.08), 0.0))  # matrix keeps length
                target.matrix = aligned
            else:
                target.matrix = end.matrix.copy()
            target.length = max(end.length * 0.6, distance * 0.08)
            target.use_deform = False
            pole = obj.data.edit_bones.new(pole_name)
            created.append(pole.name)
            pole.head = pose.pole_position(rest, names, distance, fallback,
                                           distance * pose.STRAIGHT_BULGE if straight[key] else 0.0)
            pole.tail = pole.head + (upper.tail - upper.head).normalized() * distance * 0.12
            pole.use_deform = False
            helper = None
            if key in frames:
                helper = obj.data.edit_bones.new(orient.helper_name(key))
                created.append(helper.name)
                helper.tail = Vector((0.0, max(end.length * 0.3, distance * 0.04), 0.0))
                helper.matrix = end.matrix.copy()
                helper.parent = target
                helper.use_deform = False
                helper.hide = True
            if key in plans:
                created.append(hands.create_control(obj, mapping['hand_' + key[-1]], plans[key]))
            data['limbs'][key] = {'bones': names, 'target': target.name, 'pole': pole.name,
                                  'distance': distance, 'fallback': fallback}
            if straight[key]:
                data['limbs'][key]['bend'] = straight[key]['bend']
            if helper:
                data['limbs'][key].update(helper=helper.name, offset=orient.offset(rest[names[2]], frames[key]))
        bpy.ops.object.mode_set(mode='POSE')
        deform = obj.data.collections.new(DEFORM)
        collections.append(deform)
        controls = obj.data.collections.new(CONTROLS)
        collections.append(controls)
        widgets, shapes = make_widgets(context.scene)
        height = sizes.character_height(obj, mapping)
        unit = height * control_size
        body = sizes.body_styles(obj, mapping)
        special = set(body) | {name for limb in data['limbs'].values() for name in limb['bones']}
        for name in originals:
            bone = obj.data.bones[name]
            if bone.use_deform:
                deform.assign(bone)
                controls.assign(bone)
                if name not in special:
                    decorate(obj.pose.bones[name], shapes['ring'],
                             min(unit * sizes.RING_OTHER, max(bone.length * 0.6, unit * 0.006)))
        for name, (shape, fraction) in body.items():
            controls.assign(obj.data.bones[name])
            decorate(obj.pose.bones[name], shapes[shape], unit * fraction)
        for key, limb in data['limbs'].items():
            prop = blend_key(key)
            for name, role in zip(limb['bones'], LIMBS[key]):
                controls.assign(obj.data.bones[name])
                decorate(obj.pose.bones[name], shapes['ring'], unit * sizes.limb_ring(role), key[-1])
            obj[prop] = 0.0
            obj.id_properties_ui(prop).update(min=0.0, max=1.0, default=0.0,
                                              description='0 = FK on original bones, 1 = IK targets')
            for name, kind in ((limb['target'], 'ik'), (limb['pole'], 'pole')):
                pb = obj.pose.bones[name]
                pb.rotation_mode = 'QUATERNION'
                pb.lock_scale = (True,) * 3
                if kind == 'pole':
                    pb.lock_rotation = (True,) * 3
                    pb.lock_rotation_w = True
                    pb.lock_rotations_4d = True
                controls.assign(pb.bone)
                if kind == 'pole':
                    shape, size = sizes.POLE_STYLE[0], unit * sizes.POLE_STYLE[1]
                else:
                    shape, size = sizes.ik_size(obj, mapping, key, plans[key]['chains'] if key in plans else None, height)
                    size *= control_size
                decorate(pb, shapes[shape], size, key[-1])
                if kind == 'ik' and key.startswith('leg') and 'helper' in limb and pb.custom_shape == shapes[shape]:
                    # Aligned foot control: draw its shape on the floor instead of at ankle height.
                    zmin = min(v[2] for v in SHAPES[shape]['verts'])
                    pb.custom_shape_translation = (0.0, 0.0, sizes.ground_offset(
                        obj, mapping, limb['bones'][2], zmin, size, height))
            if key in plans:
                controls.assign(obj.data.bones[plans[key]['control']])
                hands.style_control(obj.pose.bones[plans[key]['control']], shapes['box'],
                                    plans[key]['length'], key[-1])
                hands.add_constraints(obj, plans[key], constraints)
                limb['fingers'] = hands.record(plans[key])
            if 'helper' in limb:
                obj.data.bones[limb['helper']].hide = True
            lower = obj.pose.bones[limb['bones'][1]]
            if 'bend' in limb:
                constraints.append((lower, bend.add_constraint(obj, key, limb)))
            ik = lower.constraints.new('IK')
            constraints.append((lower, ik))
            ik.name = 'Rex IK ' + key
            ik.target, ik.subtarget = obj, limb['target']
            ik.pole_target, ik.pole_subtarget = obj, limb['pole']
            ik.chain_count = 2
            ik.use_stretch = False
            limb['ik_constraint'] = ik.name
            _driver(ik, obj, prop)
            end = obj.pose.bones[limb['bones'][2]]
            rotation = end.constraints.new('COPY_ROTATION')
            constraints.append((end, rotation))
            rotation.name = 'Rex End Rotation ' + key
            rotation.target, rotation.subtarget = obj, limb.get('helper', limb['target'])
            rotation.target_space = rotation.owner_space = 'POSE'
            limb['rotation_constraint'] = rotation.name
            _driver(rotation, obj, prop)
            pose.match_ik(context, obj, limb, current)
            # Calibrate against rest, so setup frame/animation does not change bone roll.
        for pb in obj.pose.bones:
            if pb.name in bases:
                pb.matrix_basis = Matrix.Identity(4)
        for limb in data['limbs'].values():
            if 'bend' in limb:
                obj.pose.bones[limb['bones'][1]].matrix_basis = bend.bent_basis(limb)
        pose.update(context, obj)
        rest_pose = pose.capture(obj, originals)
        for key, limb in data['limbs'].items():
            pose.match_ik(context, obj, limb, rest_pose)
            pose.calibrate(context, obj, key, limb, rest_pose)
        for name, matrix in bases.items():
            obj.pose.bones[name].matrix_basis = matrix
        pose.update(context, obj)
        for limb in data['limbs'].values():
            pose.match_ik(context, obj, limb, current)
        deform.is_visible = False
        hide_helpers(obj, data, collections)
        obj.show_in_front = True
        data['widgets'] = widgets.name
        obj[TAG] = json.dumps(data)
    except Exception:
        if obj.mode == 'EDIT':
            bpy.ops.object.mode_set(mode='POSE')
        for pb, constraint in reversed(constraints):
            constraint.driver_remove('influence')
            pb.constraints.remove(constraint)
        for key in data['limbs']:
            if blend_key(key) in obj:
                del obj[blend_key(key)]
        for name, values in visuals.items():
            pb = obj.pose.bones[name]
            pb.custom_shape, pb.use_custom_shape_bone_size, pb.custom_shape_scale_xyz = values[:3]
            pb.color.palette = values[3]
            pb.color.custom.normal, pb.color.custom.select, pb.color.custom.active = values[4:]
            pb.matrix_basis = bases[name]
        for collection in collections:
            obj.data.collections.remove(collection)
        if widgets:
            remove_widgets(widgets)
        bpy.ops.object.mode_set(mode='EDIT')
        for name in created:
            bone = obj.data.edit_bones.get(name)
            if bone:
                obj.data.edit_bones.remove(bone)
        obj.show_in_front = old_in_front
        raise
    finally:
        bpy.ops.object.mode_set(mode=old_mode)
        pose.update(context, obj)
    return info(obj)


def snap(context, obj, mode, limb='ALL', keyframe=False):
    """Match the visible pose and switch to IK/FK. Key both states when requested."""
    _active(context, obj)
    if mode not in {'IK', 'FK'}:
        raise ValueError('mode must be IK or FK')
    data = info(obj)
    keys = list(data['limbs']) if limb == 'ALL' else [limb]
    if any(key not in data['limbs'] for key in keys):
        raise ValueError('Unknown limb: ' + limb)
    for key in keys:
        pose.switch_limb(context, obj, key, data['limbs'][key], mode, keyframe)
    return {'mode': mode, 'limbs': keys, 'keyed': keyframe}


def bake(context, obj, mode, start, end, fast=True, replace=False):
    """Bake visible limb motion to a new action; source action remains available.

    fast=False keeps the legacy per-frame pole search (slow, same result within tolerance).
    replace=True overwrites the current action (after the baked copy verified) instead of
    leaving a new '<name> Rex IK/FK' action next to it.
    """
    from .humanoid_bake import bake_animation
    _active(context, obj)
    return bake_animation(context, obj, mode, start, end, fast, replace)
