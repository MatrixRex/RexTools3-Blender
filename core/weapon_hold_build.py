"""Create and remove weapon holds: root and weapon bones, helper bones, constraints, mesh attach.

Bones per slot (r or l):
  root                  top bone; weapon bones sit directly under it
  weapon_<slot>         the exported bone, only ever driven by constraints; the mesh hangs off it
  REX_MOUNT_<slot>      hidden; child of the main hand (or the chest), placed by the sliders
  REX_HOLD_<slot>       the control to animate; child of the mount
  REX_GRIP_<slot>_<hand>  hidden; child of the control, followed by that hand's IK control
  REX_HOLSTER_<slot>    control on the hips for putting the weapon away
  REX_SWAP_<slot>       hidden; child of the other hand (one-handed holds)
Keyable armature properties: rex_hold_<slot> (hands on weapon), rex_holster_<slot>,
rex_swap_<slot> (move to the other hand), rex_draw_<slot> (bow draw).
"""

import json

import bpy
from mathutils import Matrix, Vector

from . import humanoid_rig as rig
from . import humanoid_pose as pose
from . import humanoid_remove
from . import humanoid_bend
from . import weapon_hold as wh
from .humanoid_map import TAG as RIG_TAG, CONTROLS, HELPERS, blend_key
from .humanoid_shapes import decorate

CON = 'Rex Weapon '


def find_root(obj):
    bones = obj.data.bones
    if RIG_TAG in obj:
        name = rig.info(obj)['mapping'].get('root')
        if name:
            return name
    return next((b.name for b in bones if b.parent is None and b.name.lower() == 'root'), '')


def check(obj, slot, s, data):
    """Error text, or '' when this slot can be set up (no scene edits)."""
    if slot in data:
        return f'weapon_{slot} already has a hold; remove it first'
    for key, record in data.items():
        pair = {record['type'], s.hold_type}
        if pair not in ({'ONE'}, {'ONE', 'BOW'}):
            return 'Two weapons need one-handed holds (or a bow plus a one-handed arrow)'
        if s.weapon is not None and record.get('mesh') and record['mesh']['name'] == s.weapon.name:
            return f'{s.weapon.name} is already held by weapon_{key}'
    if s.weapon is not None and not wh.mesh_parts(s.weapon):
        return 'The weapon needs at least one mesh'
    if s.bone:
        bone = obj.data.bones.get(s.bone)
        if bone is None:
            return f'Weapon bone not found: {s.bone}'
        root = find_root(obj)
        if not root or bone.parent is None or bone.parent.name != root:
            return f'{s.bone} is not directly under the root bone'
        if obj.pose.bones[s.bone].constraints:
            return f'{s.bone} already has constraints'
    elif 'weapon_' + slot in obj.data.bones:
        return f'A bone named weapon_{slot} exists: pick it as the weapon bone'
    if RIG_TAG in obj:
        limbs = rig.info(obj)['limbs']
        need = {slot, *wh.following_hands(s.hold_type, slot)}
        missing = [side for side in need if 'arm_' + side not in limbs]
        if missing:
            return 'The Rex rig has no controls for arm ' + ', '.join(missing)
    return ''


def _edit_bone(obj, name, matrix, length, parent, deform=False):
    bone = obj.data.edit_bones.new(name)
    bone.tail = Vector((0.0, length, 0.0))
    bone.matrix = matrix
    bone.length = length
    bone.parent = obj.data.edit_bones[parent] if parent else None
    bone.use_connect = False
    bone.use_deform = deform
    return bone.name


def _driver(constraint, obj, prop):
    driver = constraint.driver_add('influence').driver
    driver.type = 'SCRIPTED'
    var = driver.variables.new()
    var.name = 'blend'
    var.type = 'SINGLE_PROP'
    var.targets[0].id = obj
    var.targets[0].data_path = '["' + prop + '"]'
    driver.expression = 'blend'


def _prop(obj, name, value, description):
    obj[name] = value
    obj.id_properties_ui(name).update(min=0.0, max=1.0, default=value, description=description)


def _copy(obj, owner, target, name, prop=None):
    con = obj.pose.bones[owner].constraints.new('COPY_TRANSFORMS')
    con.name = CON + name
    con.target, con.subtarget = obj, target
    con.target_space = con.owner_space = 'POSE'
    if prop:
        _driver(con, obj, prop)
    return con.name


def _shape(obj, info, name, shape, size, side):
    widgets = bpy.data.collections.get(info.get('widgets', ''))
    mesh = next((o for o in widgets.objects if o.name.startswith('REX_Widget_' + shape)), None) if widgets else None
    if mesh is not None:
        decorate(obj.pose.bones[name], mesh, size, side)


def _collect(obj, name, collection_name, hidden=False):
    collection = obj.data.collections.get(collection_name)
    if collection is None:
        collection = obj.data.collections.new(collection_name)
        if hidden:
            collection.is_visible = False
    collection.assign(obj.data.bones[name])
    obj.data.bones[name].hide = hidden


def _attach_mesh(obj, weapon, bone_name):
    """Remember where the weapon was and parent it to the weapon bone."""
    base = weapon.matrix_world.copy()
    rot = base.copy()
    rot.translation = Vector()
    low, high = wh.mesh_bounds(weapon, rot)
    record = {
        'name': weapon.name, 'world': [list(r) for r in base], 'low': list(low), 'high': list(high),
        'parent': weapon.parent.name if weapon.parent else '', 'parent_type': weapon.parent_type,
        'parent_bone': weapon.parent_bone, 'inverse': [list(r) for r in weapon.matrix_parent_inverse],
        'basis': [list(r) for r in weapon.matrix_basis],
    }
    weapon.parent = obj
    weapon.parent_type = 'BONE'
    weapon.parent_bone = bone_name
    return record


def build(context, obj, slot):
    """Set up the hold described by obj.rex_weapon_hold.slot_<slot>. Returns warnings."""
    s = getattr(obj.rex_weapon_hold, 'slot_' + slot)
    data = wh.read(obj)
    error = check(obj, slot, s, data)
    if error:
        raise ValueError(error)
    if RIG_TAG not in obj:
        rig.build_rig(context, obj)
    humanoid_bend.upgrade(context, obj)     # rigs built before straight limbs were handled
    info = rig.info(obj)
    need = {slot, *wh.following_hands(s.hold_type, slot)}
    if any('arm_' + side not in info['limbs'] for side in need):
        raise ValueError('The Rex rig has no controls for one of the arms this hold needs')

    mapping = info['mapping']
    bones = obj.data.bones
    hold, off = s.hold_type, wh.other(slot)
    forward, up, right = wh.character_axes(obj, info)
    arm = info['limbs']['arm_' + slot]
    reach = arm['distance']
    unit = reach * 0.2
    shoulder = bones[arm['bones'][0]].head_local
    shoulder_off = bones[info['limbs']['arm_' + off]['bones'][0]].head_local if 'arm_' + off in info['limbs'] else shoulder
    width = abs((shoulder - shoulder_off).dot(right))

    if s.weapon is not None:
        rot = s.weapon.matrix_world.copy()
        rot.translation = Vector()
        _, length = wh.mesh_fit(*wh.mesh_bounds(s.weapon, rot), rot, s.flip, s.roll, s.scale)
    else:
        length = reach

    chest = mapping.get('chest') or mapping.get('spine') or mapping['pelvis']
    pelvis = mapping['pelvis']
    # Default ready position, in front of the body on the main hand's side.
    frame = Matrix((right, forward, up)).transposed().to_4x4()
    centre = (shoulder + shoulder_off) * 0.5
    sign = 1.0 if slot == 'r' else -1.0
    grip_point = centre + right * sign * width * 0.25 - up * reach * 0.55 + forward * reach * 0.5
    ready = frame.copy()
    ready.translation = grip_point - forward * length * s.main_pos - up * s.main_offset
    holster = (Matrix.Rotation(-0.5 * 3.14159265 * 0.85, 4, 'X'))
    holster = frame @ holster
    holster.translation = bones[pelvis].head_local - forward * reach * 0.45 + right * sign * width * 0.45 + up * length * 0.4

    hand = bones[arm['bones'][2]]
    mount_parent = chest if hold == 'TWO_WEAPON' else hand.name
    mount_matrix = ready if hold == 'TWO_WEAPON' else hand.matrix_local.copy()
    follow = wh.following_hands(hold, slot)
    old_mode = obj.mode
    record = {'type': hold, 'length': length, 'grips': {}, 'created': [], 'constraints': [], 'restore': {}}
    bone_name = s.bone or 'weapon_' + slot
    root = find_root(obj)

    bpy.ops.object.mode_set(mode='EDIT')
    try:
        if not root:
            tops = [b.name for b in obj.data.edit_bones if b.parent is None]
            root = _edit_bone(obj, 'root', Matrix.Identity(4), reach * 0.5, '')
            for name in tops:
                obj.data.edit_bones[name].parent = obj.data.edit_bones[root]
        if not s.bone:
            record['created'].append(_edit_bone(obj, bone_name, ready, reach * 0.4, root, deform=True))
        record['bone'] = bone_name
        mount = _edit_bone(obj, 'REX_MOUNT_' + slot, mount_matrix, unit * 0.5, mount_parent)
        control = _edit_bone(obj, 'REX_HOLD_' + slot, mount_matrix, reach * 0.35, mount)
        record.update(mount=mount, control=control)
        record['created'] += [mount, control]
        for side in follow:
            name = _edit_bone(obj, f'REX_GRIP_{slot}_{side}', mount_matrix, unit * 0.4, control)
            record['grips'][side] = name
            record['created'].append(name)
        if hold == 'BOW':
            record['draw'] = _edit_bone(obj, 'REX_DRAW_' + slot, mount_matrix, unit * 0.4, control)
            record['created'].append(record['draw'])
        if hold == 'ONE' and not data and 'arm_' + off in info['limbs']:
            off_hand = obj.data.edit_bones[info['limbs']['arm_' + off]['bones'][2]]
            record['swap'] = _edit_bone(obj, 'REX_SWAP_' + slot, off_hand.matrix.copy(), unit * 0.4, off_hand.name)
            record['created'].append(record['swap'])
        record['holster'] = _edit_bone(obj, 'REX_HOLSTER_' + slot, holster, reach * 0.25, pelvis)
        record['created'].append(record['holster'])
    finally:
        bpy.ops.object.mode_set(mode=old_mode if old_mode != 'EDIT' else 'POSE')

    if not info['mapping'].get('root'):
        info['mapping']['root'] = root                 # so the cycle generators find it
        obj[RIG_TAG] = json.dumps(info)
    pb = obj.pose.bones
    for name in record['created']:
        pb[name].rotation_mode = 'QUATERNION'
        hidden = name.startswith(('REX_MOUNT_', 'REX_GRIP_', 'REX_SWAP_', 'REX_DRAW_'))
        _collect(obj, name, HELPERS if hidden else CONTROLS, hidden)
    _shape(obj, info, record['control'], 'box', reach * 0.12, slot)
    _shape(obj, info, record['holster'], 'diamond', reach * 0.1, slot)

    # Weapon bone: control, then (optionally) the other hand, then the holster.
    weapon_cons = [_copy(obj, bone_name, record['control'], 'Hold')]
    if record.get('swap'):
        _prop(obj, 'rex_swap_' + slot, 0.0, 'Move the weapon to the other hand (keyable)')
        weapon_cons.append(_copy(obj, bone_name, record['swap'], 'Swap', 'rex_swap_' + slot))
    _prop(obj, 'rex_holster_' + slot, 0.0, 'Put the weapon at the holster bone (keyable)')
    weapon_cons.append(_copy(obj, bone_name, record['holster'], 'Holster', 'rex_holster_' + slot))
    record['constraints'] += [[bone_name, name] for name in weapon_cons]

    if follow:
        _prop(obj, 'rex_hold_' + slot, 1.0, 'Hands locked to the weapon (keyable)')
    for side in follow:
        limb = info['limbs']['arm_' + side]
        target, pole = limb['target'], limb['pole']
        blend = blend_key('arm_' + side)
        record['restore'][side] = {'ik': float(obj[blend]),
                                   'pole': [list(r) for r in pb[pole].matrix_basis],
                                   'curl': 1.0}
        record['constraints'].append(
            [target, _copy(obj, target, record['grips'][side], 'Grip ' + slot, 'rex_hold_' + slot)])
        if record.get('draw'):
            _prop(obj, 'rex_draw_' + slot, 0.0, 'Pull the string hand back (keyable)')
            record['constraints'].append(
                [target, _copy(obj, target, record['draw'], 'Draw ' + slot, 'rex_draw_' + slot)])
        obj[blend] = 1.0
    for side in ([slot, off] if hold != 'ONE' else [slot]):
        limb = info['limbs'].get('arm_' + side, {})
        if 'fingers' in limb:
            record.setdefault('curls', {})[limb['fingers']['control']] = pb[limb['fingers']['control']].scale.y

    if s.weapon is not None:
        record['mesh'] = _attach_mesh(obj, s.weapon, bone_name)
    data = wh.read(obj)
    data[slot] = record
    wh.write(obj, data)
    wh.refresh(obj, info, slot)
    pose.update(context, obj)

    if hold == 'TWO_WEAPON':
        # Level and pointing forward in the pose the character is in now (hunched or not).
        heads = [pb[info['limbs']['arm_' + side]['bones'][0]].matrix.translation for side in follow]
        spot = (heads[0] + heads[1]) * 0.5 + right * sign * width * 0.05 - up * reach * 0.5 + forward * reach * 0.3
        level = frame.copy()
        level.translation = spot - forward * length * s.main_pos - up * s.main_offset
        pb[record['control']].matrix = level
        pose.update(context, obj)

    # Elbows down, out and back.
    for side in follow:
        limb = info['limbs']['arm_' + side]
        outward = right if side == 'r' else -right
        direction = (outward * 0.7 - up * 0.6 - forward * 0.5).normalized()
        upper, target = pb[limb['bones'][0]], pb[limb['target']]
        middle = (upper.matrix.translation + target.matrix.translation) * 0.5
        matrix = pb[limb['pole']].matrix.copy()
        matrix.translation = middle + direction * limb['distance']
        pb[limb['pole']].matrix = matrix
        pose.update(context, obj)
    obj.update_tag()
    context.scene.frame_set(context.scene.frame_current)
    return reach_warnings(context, obj, slot)


def reach_warnings(context, obj, slot):
    """Hands that cannot reach their grip in the current pose."""
    record = wh.read(obj).get(slot)
    if not record:
        return []
    info = rig.info(obj)
    pose.update(context, obj)
    out = []
    for side in record['grips']:
        limb = info['limbs']['arm_' + side]
        hand, target = obj.pose.bones[limb['bones'][2]], obj.pose.bones[limb['target']]
        gap = (hand.matrix.translation - target.matrix.translation).length
        if gap > limb['distance'] * 0.03:
            out.append(f"{'Right' if side == 'r' else 'Left'} hand is {gap:.2f} short of its grip")
    return out


def remove(context, obj, slot):
    """Undo one hold. The root bone and the Rex controls stay."""
    data = wh.read(obj)
    record = data.pop(slot, None)
    if record is None:
        raise ValueError(f'No hold on weapon_{slot}')
    info = rig.info(obj)
    mesh = record.get('mesh')
    weapon = bpy.data.objects.get(mesh['name']) if mesh else None
    if weapon is not None:
        weapon.parent = bpy.data.objects.get(mesh['parent']) if mesh['parent'] else None
        weapon.parent_type = mesh['parent_type']
        weapon.parent_bone = mesh['parent_bone']
        weapon.matrix_parent_inverse = Matrix(mesh['inverse'])
        weapon.matrix_basis = Matrix(mesh['basis'])
    for owner, name in record['constraints']:
        pb = obj.pose.bones.get(owner)
        con = pb.constraints.get(name) if pb else None
        if con is not None:
            try:
                con.driver_remove('influence')
            except (TypeError, RuntimeError):
                pass
            pb.constraints.remove(con)
    for side, saved in record['restore'].items():
        limb = info['limbs']['arm_' + side]
        obj[blend_key('arm_' + side)] = saved['ik']
        obj.pose.bones[limb['pole']].matrix_basis = Matrix(saved['pole'])
    for control, scale in record.get('curls', {}).items():
        if control in obj.pose.bones:
            obj.pose.bones[control].scale.y = scale
    prefixes = ('rex_hold_', 'rex_holster_', 'rex_swap_', 'rex_draw_')
    # Keys left behind would override the next hold set up with the same bone names.
    humanoid_remove.drop_keys(obj, record['created'], [prefix + slot for prefix in prefixes])
    for prefix in prefixes:
        if prefix + slot in obj:
            del obj[prefix + slot]
    old_mode = obj.mode
    bpy.ops.object.mode_set(mode='EDIT')
    try:
        for name in record['created']:
            bone = obj.data.edit_bones.get(name)
            if bone:
                obj.data.edit_bones.remove(bone)
    finally:
        bpy.ops.object.mode_set(mode=old_mode)
    wh.write(obj, data)
    obj.update_tag()
    context.scene.frame_set(context.scene.frame_current)
