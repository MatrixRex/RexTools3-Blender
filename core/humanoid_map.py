"""Humanoid roles, conservative name detection, and preflight checks (no scene edits)."""

import re

from . import humanoid_fingers

LIMBS = {
    'arm_l': ('upper_arm_l', 'forearm_l', 'hand_l'),
    'arm_r': ('upper_arm_r', 'forearm_r', 'hand_r'),
    'leg_l': ('thigh_l', 'shin_l', 'foot_l'),
    'leg_r': ('thigh_r', 'shin_r', 'foot_r'),
}
BODY = ('root', 'pelvis', 'spine', 'chest', 'neck', 'head', 'shoulder_l', 'shoulder_r')
ROLES = BODY + tuple(role for chain in LIMBS.values() for role in chain)
LABELS = {role: role.replace('_', ' ').title() for role in ROLES}
TAG = 'rex_humanoid_rig'
DEFORM = 'Rex Deform'
CONTROLS = 'Rex Controls'
HELPERS = 'Rex Helpers'


def control_names(limb):
    return 'REX_IK_' + limb, 'REX_POLE_' + limb


def blend_key(limb):
    return 'rex_ik_' + limb


def _normal(name):
    name = name.rsplit(':', 1)[-1].lower()
    return re.sub(r'[^a-z0-9]', '', name.removeprefix('mixamorig'))


def detect_mapping(obj):
    """Return {role: bone_name}. Ambiguous/missing names remain empty for review.

    Supports common Mixamo, Blender .L/.R, and Unreal names. No fuzzy matching.
    Explicit mappings always take precedence over detection in build_rig().
    """
    aliases = {
        'root': ('root', 'master'), 'pelvis': ('hips', 'pelvis', 'hip'),
        'spine': ('spine', 'spine01'), 'chest': ('chest', 'spine2', 'spine03'),
        'neck': ('neck', 'neck01'), 'head': ('head',),
    }
    parts = {'shoulder': ('shoulder', 'clavicle'), 'upper_arm': ('upperarm', 'arm'),
             'forearm': ('forearm', 'lowerarm'), 'hand': ('hand',),
             'thigh': ('thigh', 'upleg', 'upperleg'), 'shin': ('shin', 'calf', 'leg', 'lowerleg'), 'foot': ('foot',)}
    for side, word in (('l', 'left'), ('r', 'right')):
        for part, names in parts.items():
            aliases[part + '_' + side] = tuple(
                alias for n in names for alias in (n + side, side + n, word + n, n + word))
    found = {}
    for role in ROLES:
        matches = [b.name for b in obj.data.bones if _normal(b.name) in aliases[role]]
        found[role] = matches[0] if len(matches) == 1 else ''
    return found


def validate_mapping(obj, mapping, fingers=None):
    """Structured preflight for agents/UI. Invalid input never changes the armature.

    Require a pelvis, head and at least one complete direct three-bone limb.
    Twist/helper bones are left untouched; mapping across them is rejected.
    ``fingers`` ({limb: [root bone or {'root', 'thumb'}]}) adds a curl controller per hand.
    """
    errors, warnings = [], []
    if not obj or obj.type != 'ARMATURE':
        return {'valid': False, 'errors': ['Select an armature'], 'warnings': [], 'limbs': []}
    if not isinstance(mapping, dict):
        return {'valid': False, 'errors': ['Bone map must be a JSON object'], 'warnings': [], 'limbs': []}
    if obj.library or obj.data.library or obj.override_library or obj.data.users > 1:
        errors.append('Use a local, single-user armature (no linked data or library overrides)')
    if not hasattr(obj.data, 'collections'):
        errors.append('Bone collections require Blender 4.0 or newer')
    if obj.mode not in {'OBJECT', 'POSE'}:
        errors.append('Leave Edit Mode before building controllers')
    if TAG in obj:
        errors.append('This armature already has Rex humanoid controllers')
    if any(obj.data.collections.get(name) for name in (DEFORM, CONTROLS, HELPERS)):
        errors.append('Reserved Rex bone collection names already exist')
    unknown = set(mapping) - set(ROLES)
    if unknown:
        errors.append('Unknown roles: ' + ', '.join(sorted(str(role) for role in unknown)))
    used = []
    for role, name in mapping.items():
        if not isinstance(name, str):
            errors.append(f'{role}: bone name must be text')
        elif name:
            if name not in obj.data.bones:
                errors.append(f'{role}: missing bone {name}')
            if name in used:
                errors.append(f'{name} is assigned to multiple roles')
            used.append(name)
    for role in ('pelvis', 'head'):
        if not mapping.get(role):
            errors.append(f'Assign {role}')
    limbs = []
    for limb, roles in LIMBS.items():
        names = [mapping.get(r, '') for r in roles]
        if not any(names):
            warnings.append(f'{limb}: no IK controls requested')
            continue
        if not all(isinstance(n, str) and n in obj.data.bones for n in names):
            errors.append(f'{limb}: assign all three limb bones')
            continue
        bones = [obj.data.bones[n] for n in names]
        if bones[1].parent != bones[0] or bones[2].parent != bones[1]:
            errors.append(f'{limb}: upper, lower and end must be direct parent/child bones')
        tolerance = max(b.length for b in bones) * 0.001
        if any(b.length < 1e-6 for b in bones):
            errors.append(f'{limb}: zero-length bone')
        if any((a.tail_local - b.head_local).length > tolerance for a, b in zip(bones, bones[1:])):
            errors.append(f'{limb}: joints must meet at bone heads/tails')
        for name in names:
            pb = obj.pose.bones[name]
            if pb.constraints:
                errors.append(f'{name}: existing constraints need to be resolved before setup')
            if pb.lock_ik_x or pb.lock_ik_y or pb.lock_ik_z or any(
                    getattr(pb, 'use_ik_limit_' + axis) for axis in 'xyz'):
                errors.append(f'{name}: disable existing IK locks/limits before setup')
        for name in control_names(limb):
            if name in obj.data.bones:
                errors.append(f'Reserved control name already exists: {name}')
        if blend_key(limb) in obj:
            errors.append(f'Reserved IK property already exists: {blend_key(limb)}')
        limbs.append(limb)
    for limb, entries in (fingers or {}).items():
        if entries and limb in limbs:
            errors += humanoid_fingers.resolve(obj, mapping, limb, entries)[1]
        elif entries:
            errors.append(f'{limb}: fingers need a complete {limb} arm mapping')
    if not limbs:
        errors.append('Assign at least one complete arm or leg')
    anim = obj.animation_data
    if anim and anim.drivers:
        errors.append('Existing armature drivers are unsupported for controller conversion')
    if anim and anim.use_tweak_mode:
        errors.append('Leave NLA tweak mode first')
    if any(abs(s) < 1e-8 for s in obj.scale):
        errors.append('Armature scale cannot be zero')
    return {'valid': not errors, 'errors': errors, 'warnings': warnings, 'limbs': limbs}
