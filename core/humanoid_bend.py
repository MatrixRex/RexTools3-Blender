"""Bend direction for limbs that are (nearly) straight at rest.

A straight arm or leg says nothing about which way its elbow or knee folds: what little bend the
rest pose has is modelling noise. For those limbs the rig assumes anatomy (elbows fold back, knees
forward) and gives IK a fixed starting bend on the forearm / shin, so neither the noise nor FK
animation underneath decides where the joint goes. The constraint follows the limb's IK blend, so
FK is untouched.

``limb`` records of such limbs get 'bend' (local XYZ rotation of the lower bone), 'fallback' (joint
direction in the upper bone's space) and 'bend_constraint'.
"""

import json
import math

import bpy
from mathutils import Euler, Matrix, Vector

from .humanoid_map import TAG, LIMBS, blend_key
from . import humanoid_pose as pose
from . import humanoid_orient as orient
from . import weapon_hold as wh

STRAIGHT = math.radians(10.0)   # rest bends below this are not trusted
BEND = math.radians(20.0)       # starting bend handed to the IK solver


def _forward(obj, mapping):
    up = (obj.matrix_world.to_3x3().inverted_safe() @ Vector((0, 0, 1))).normalized()
    feet = [orient.foot_frame(obj, mapping, 'leg_' + s).col[1] for s in 'lr'
            if all(mapping.get(r) for r in LIMBS['leg_' + s])]
    forward = sum(feet, Vector()) if feet else obj.matrix_world.to_3x3().inverted_safe() @ Vector((0, -1, 0))
    forward -= up * forward.dot(up)
    return forward.normalized(), up


def plan(obj, mapping, key, names):
    """{'bend', 'fallback'} for a nearly straight limb, None when its rest bend can be trusted."""
    upper, lower, end = (obj.data.bones[n] for n in names)
    along = (lower.head_local - upper.head_local).normalized()
    fore = (end.head_local - lower.head_local).normalized()
    if along.angle(fore, 0.0) >= STRAIGHT:
        return None
    forward, up = _forward(obj, mapping)
    wanted = -forward if key.startswith('arm') else forward
    joint = wanted - along * wanted.dot(along)
    if joint.length < 0.1:                      # the limb itself points forward or back
        joint = -up - along * (-up).dot(along)
    joint.normalize()
    # The joint sticks out towards ``joint`` when the lower bone turns away from it.
    bent = along * math.cos(BEND) - joint * math.sin(BEND)
    rest = lower.matrix_local.to_quaternion()
    local = rest.inverted() @ fore.rotation_difference(bent) @ rest
    fallback = upper.matrix_local.to_3x3().normalized().inverted() @ joint
    return {'bend': list(local.to_euler('XYZ')), 'fallback': list(fallback)}


def bent_basis(limb):
    return Euler(limb['bend'], 'XYZ').to_matrix().to_4x4()


def add_constraint(obj, key, limb):
    """The starting bend as a Limit Rotation on the lower bone, active as far as the limb is in IK."""
    con = obj.pose.bones[limb['bones'][1]].constraints.new('LIMIT_ROTATION')
    con.name = 'Rex Bend ' + key
    con.owner_space = 'LOCAL'
    con.euler_order = 'XYZ'
    for axis, value in zip('xyz', limb['bend']):
        setattr(con, 'use_limit_' + axis, True)
        setattr(con, 'min_' + axis, value)
        setattr(con, 'max_' + axis, value)
    driver = con.driver_add('influence').driver
    driver.type = 'SCRIPTED'
    var = driver.variables.new()
    var.name, var.type = 'blend', 'SINGLE_PROP'
    var.targets[0].id = obj
    var.targets[0].data_path = '["' + blend_key(key) + '"]'
    driver.expression = 'blend'
    limb['bend_constraint'] = con.name
    return con


def _calibrate(context, obj, limbs):
    """Pole angles of ``limbs`` against the rest pose with the starting bend. Restores everything."""
    anim = obj.animation_data
    action = anim.action if anim else None
    slot = anim.action_slot if action else None
    nla = anim.use_nla if anim else False
    bases = {pb.name: pb.matrix_basis.copy() for pb in obj.pose.bones}
    blends = {blend_key(k): obj.get(blend_key(k), 0.0) for k in limbs}
    controls = [limb[k] for limb in limbs.values() for k in ('target', 'pole')]
    muted = [c for name in controls for c in obj.pose.bones[name].constraints if not c.mute]
    try:
        if anim:
            anim.action = None
            anim.use_nla = False
        for con in muted:
            con.mute = True
        for pb in obj.pose.bones:
            pb.matrix_basis = Matrix.Identity(4)
        for key, limb in limbs.items():
            obj[blend_key(key)] = 0.0
            obj.pose.bones[limb['bones'][1]].matrix_basis = bent_basis(limb)
        pose.update(context, obj)
        rest = pose.capture(obj, [n for limb in limbs.values() for n in limb['bones']])
        for key, limb in limbs.items():
            pose.match_ik(context, obj, limb, rest)
            pose.calibrate(context, obj, key, limb, rest)
    finally:
        for con in muted:
            con.mute = False
        for name, matrix in bases.items():
            obj.pose.bones[name].matrix_basis = matrix
        for prop, value in blends.items():
            obj[prop] = value
        if anim:
            anim.use_nla = nla
            if action:
                anim.action = action
                anim.action_slot = slot
        pose.update(context, obj)


def upgrade(context, obj):
    """Give the straight limbs of an already built rig their bend direction. Returns their keys."""
    data = json.loads(obj[TAG])
    todo = {}
    for key, limb in data['limbs'].items():
        if 'bend' in limb:
            continue
        found = plan(obj, data['mapping'], key, limb['bones'])
        if found:
            limb.update(found)
            todo[key] = limb
    if not todo:
        return []
    matched = {name: obj.pose.bones[name].matrix.copy() for limb in todo.values() for name in (limb['pole'],)}
    old_rest = {name: obj.data.bones[name].matrix_local.copy() for name in matched}
    for key, limb in todo.items():
        add_constraint(obj, key, limb)
        stack = obj.pose.bones[limb['bones'][1]].constraints
        stack.move(len(stack) - 1, stack.find(limb['ik_constraint']))

    # The rest position of the pole moves in front of the knee / behind the elbow as well.
    heads = {}
    for limb in todo.values():
        rest = {n: obj.data.bones[n].matrix_local.copy() for n in limb['bones']}
        heads[limb['pole']] = pose.pole_position(rest, limb['bones'], limb['distance'], limb['fallback'],
                                                 limb['distance'])
    mode = obj.mode
    bpy.ops.object.mode_set(mode='EDIT')
    try:
        for name, head in heads.items():
            bone = obj.data.edit_bones[name]
            offset = head - bone.head
            bone.head += offset
            bone.tail += offset
    finally:
        bpy.ops.object.mode_set(mode=mode)
    obj[TAG] = json.dumps(data)
    _calibrate(context, obj, todo)

    # Poles stay where they were posed for limbs in IK; in FK they follow the limb.
    for key, limb in todo.items():
        if obj.get(blend_key(key), 0.0) >= 0.5:
            obj.pose.bones[limb['pole']].matrix = matched[limb['pole']]
        else:
            pose.match_ik(context, obj, limb, pose.capture(obj, limb['bones']))
        pose.update(context, obj)

    # Weapon holds remember the pole pose to restore; express it against the new rest position.
    holds = wh.read(obj)
    for record in holds.values():
        for side, saved in record.get('restore', {}).items():
            name = todo.get('arm_' + side, {}).get('pole')
            if name:
                basis = obj.data.bones[name].matrix_local.inverted() @ old_rest[name] @ Matrix(saved['pole'])
                saved['pole'] = [list(row) for row in basis]
    wh.write(obj, holds)
    return list(todo)
