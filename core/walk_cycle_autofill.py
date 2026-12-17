"""Finds the Walk Cycle Creator's bones on a rig: Rex humanoid controllers first, then common names.

``find_bones`` is read-only and returns plain values for the property group.
"""

import json
import re

from . import humanoid_map
from . import weapon_hold as wh

WEAPON_WORDS = ('weapon', 'sword', 'blade', 'gun', 'rifle', 'pistol', 'staff', 'spear', 'axe', 'bow', 'shield')

# Rigify-style and generic IK control names, normalised (lowercase, letters and digits only).
IK_ALIASES = {
    'leg_l': ('footikl', 'ikfootl', 'footikleft', 'ikfootleft', 'lfootik', 'ikfoot', 'ikleftfoot'),
    'leg_r': ('footikr', 'ikfootr', 'footikright', 'ikfootright', 'rfootik', 'ikrightfoot'),
    'arm_l': ('handikl', 'ikhandl', 'handikleft', 'ikhandleft', 'lhandik', 'iklefthand'),
    'arm_r': ('handikr', 'ikhandr', 'handikright', 'ikhandright', 'rhandik', 'ikrighthand'),
    'hip': ('torso', 'hips', 'pelvis', 'hip'),
    'chest': ('chest', 'spine2', 'spine03', 'upperchest'),
    'head': ('head',),
    'root': ('root', 'master'),
}


def _normal(name):
    return re.sub(r'[^a-z0-9]', '', name.rsplit(':', 1)[-1].lower().removeprefix('mixamorig'))


def _match(obj, aliases):
    found = [b.name for b in obj.data.bones if _normal(b.name) in aliases]
    return found[0] if len(found) == 1 else ''


def rex_info(obj):
    """The Rex humanoid rig data stored on ``obj``, or None."""
    raw = obj.get(humanoid_map.TAG)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _held_by(obj, bone_name, hands):
    """Which of the hand bones (side: name) the bone is a descendant of."""
    bone = obj.data.bones.get(bone_name)
    held = []
    while bone is not None:
        for side, hand in hands.items():
            if hand and bone.name == hand:
                held.append(side)
        bone = bone.parent
    return held


def _attached_arms(obj, weapon, arm_bones):
    """Sides whose hand control is attached to the weapon (Child Of, or a weapon hold grip)."""
    held = []
    for side, name in arm_bones.items():
        pb = obj.pose.bones.get(name) if name else None
        if pb is not None and wh.attached_to(obj, pb, weapon):
            held.append(side)
    return held


def _weapon(obj, taken, hands, arm_bones):
    control, hand = wh.animated_weapon(obj)
    if control:
        return control, hand
    for bone in obj.data.bones:
        if bone.name in taken or not any(w in _normal(bone.name) for w in WEAPON_WORDS):
            continue
        held = _held_by(obj, bone.name, hands) or _attached_arms(obj, bone.name, arm_bones)
        hand = 'BOTH' if len(held) > 1 else {'l': 'LEFT', 'r': 'RIGHT'}.get(held[0] if held else '', 'NONE')
        return bone.name, hand
    return '', 'NONE'


def find_bones(obj):
    """(values, source, ik_limbs): property values for the bone slots, 'Rex' or 'names', and the
    Rex limbs that still need switching to IK.

    Rex humanoid rigs give the leg and hand IK targets plus the body bones. Other rigs are
    matched by name.
    """
    values = {}
    info = rex_info(obj)
    mapping = {}
    ik_limbs = []
    if info:
        mapping = info.get('mapping', {})
        limbs = info.get('limbs', {})
        for role in ('leg_l', 'leg_r', 'arm_l', 'arm_r'):
            if role in limbs and limbs[role]['target'] in obj.data.bones:
                values['bone_' + role] = limbs[role]['target']
                ik_limbs.append(role)
            elif mapping.get(role):
                values['bone_' + role] = mapping[role]
        values['arm_mode'] = 'IK'
        source = 'Rex'
    else:
        mapping = humanoid_map.detect_mapping(obj)
        source = 'names'
        for role, aliases in IK_ALIASES.items():
            if role.startswith(('leg', 'arm')):
                name = _match(obj, aliases)
                if name:
                    values['bone_' + role] = name
        for role, limb in (('leg_l', 'foot_l'), ('leg_r', 'foot_r')):
            if 'bone_' + role not in values and mapping.get(limb):
                values['bone_' + role] = mapping[limb]
        arms_ik = all(('bone_' + r) in values and _is_ik(obj, values['bone_' + r])
                      for r in ('arm_l', 'arm_r'))
        if not arms_ik:
            for role, limb in (('arm_l', 'upper_arm_l'), ('arm_r', 'upper_arm_r')):
                if mapping.get(limb):
                    values['bone_' + role] = mapping[limb]
            values['arm_mode'] = 'FK'
        else:
            values['arm_mode'] = 'IK'
        for slot, aliases in (('hip', IK_ALIASES['hip']), ('chest', IK_ALIASES['chest']),
                              ('head', IK_ALIASES['head']), ('root', IK_ALIASES['root'])):
            name = _match(obj, aliases)
            if name:
                values['bone_' + slot] = name
    if info:
        for slot, roles in (('hip', ('pelvis',)), ('chest', ('chest', 'spine')),
                            ('head', ('head',)), ('root', ('root',))):
            for role in roles:
                if mapping.get(role):
                    values['bone_' + slot] = mapping[role]
                    break
    taken = set(v for k, v in values.items() if k.startswith('bone_'))
    name, hand = _weapon(obj, taken, {'l': mapping.get('hand_l', ''), 'r': mapping.get('hand_r', '')},
                        {'l': values.get('bone_arm_l', ''), 'r': values.get('bone_arm_r', '')})
    if name:
        values['bone_weapon'] = name
        values['weapon_hand'] = hand
        values['use_weapon'] = True
    return values, source, ik_limbs


def _is_ik(obj, name):
    """True when ``name`` is the target of an IK constraint, or is named like an IK control."""
    from . import walk_cycle_rig as wcr
    return wcr.ik_chain(obj, name) is not None or 'ik' in _normal(name)
