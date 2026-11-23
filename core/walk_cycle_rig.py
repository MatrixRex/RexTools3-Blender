"""Rig checks for the Walk Cycle Creator: how far each IK leg can reach, and swapped leg slots.

All distances here are in armature space; callers convert to world units.
"""

import math

from mathutils import Vector

from . import walk_cycle_speed as speed

LEG_SLOTS = ('bone_leg_l', 'bone_leg_r', 'bone_arm_l', 'bone_arm_r')
REACH_MARGIN = 0.97   # keep a little bend so IK never locks straight


def ik_chain(obj, target_name):
    """(top bone, chain length) of the IK constraint that uses ``target_name``, or None."""
    for pb in obj.pose.bones:
        for con in pb.constraints:
            if con.type != 'IK' or con.target != obj or con.subtarget != target_name or con.mute:
                continue
            bones, bone, count = [], pb.bone, con.chain_count or 255
            while bone is not None and len(bones) < count:
                bones.append(bone)
                bone = bone.parent
            if not con.use_tail:
                bones = bones[1:]   # the owner's head is the end point; its length doesn't count
            if not bones:
                return None
            return bones[-1], sum(b.length for b in bones)
    return None


def max_half_stride(obj, target_name, body_drop=0.0):
    """Largest forward/back foot offset that keeps the leg bent, or None if not an IK leg."""
    found = ik_chain(obj, target_name)
    target = obj.data.bones.get(target_name)
    if found is None or target is None:
        return None
    top, length = found
    joint = top.head_local - Vector((0.0, 0.0, body_drop))
    r = target.head_local - joint
    reach = REACH_MARGIN * length
    side = r.x * r.x + r.z * r.z
    if side >= reach * reach:
        return 0.0
    return max(0.0, math.sqrt(reach * reach - side) - abs(r.y))


def stride_limits(obj, props, unit):
    """{bone name: max stride in world units} for the assigned legs that are IK targets."""
    limits = {}
    drop = props.body_drop * unit
    quad = props.walk_mode == 'QUADRUPEDAL'
    slots = LEG_SLOTS if quad else LEG_SLOTS[:2]
    for attr in slots:
        name = getattr(props, attr)
        if not name or name in limits:
            continue
        half = max_half_stride(obj, name, drop)
        if half is not None:
            limits[name] = 2.0 * half / unit
    return limits


def legs_swapped(obj, props):
    """True when the hind slots hold bones that sit in front of the front slots (forward is -Y)."""
    if props.walk_mode != 'QUADRUPEDAL':
        return False
    bones = obj.data.bones

    def mean_y(attrs):
        ys = [bones[n].head_local.y for n in (getattr(props, a) for a in attrs) if n and n in bones]
        return sum(ys) / len(ys) if ys else None

    hind = mean_y(('bone_leg_l', 'bone_leg_r'))
    front = mean_y(('bone_arm_l', 'bone_arm_r'))
    return hind is not None and front is not None and hind < front


def world_unit(obj):
    """Armature-space units per world unit (1 / average object scale)."""
    scale = obj.matrix_world.to_scale()
    return 3.0 / max(abs(scale.x) + abs(scale.y) + abs(scale.z), 1e-6)


def _leg_names(props):
    slots = LEG_SLOTS if props.walk_mode == 'QUADRUPEDAL' else LEG_SLOTS[:2]
    return [n for n in dict.fromkeys(getattr(props, a) for a in slots) if n]


def fit_stride(obj, props, unit):
    """(stride, body drop) in world units that let every IK leg reach without locking straight.

    Keeps the current stride when lowering the body is enough (up to a third of the shortest
    leg), so legs keep moving; only shortens the stride when it is not. Returns None when no
    assigned leg is an IK target.
    """
    chains = {n: ik_chain(obj, n) for n in _leg_names(props)}
    chains = {n: c for n, c in chains.items() if c is not None}
    if not chains:
        return None
    shortest = min(length for _, length in chains.values())   # armature space
    scale = speed.stride_factor(props)   # speed lengthens the stride set in the panel
    target = props.stride_length * scale * unit
    if target < 0.02 * shortest:
        target = 0.6 * shortest   # no usable stride set: a natural walking stride

    def limit(drop):
        return 2.0 * min(max_half_stride(obj, n, drop) for n in chains)

    max_drop = shortest / 3.0
    if limit(max_drop) < target:
        drop = max_drop
        return limit(drop) / unit / scale, drop / unit
    lo, hi = 0.0, max_drop
    if limit(0.0) >= target:
        hi = 0.0
    for _ in range(30):
        if hi - lo < 1e-5:
            break
        mid = (lo + hi) / 2.0
        if limit(mid) >= target:
            hi = mid
        else:
            lo = mid
    return target / unit / scale, hi / unit
