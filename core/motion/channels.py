"""Bone channel I/O: read the artist's pose (current or keyed), convert Pose <-> channel values, write keys.

Channel keys are ``(bone name, property, index)``; values are plain floats, so locked frames can be
pinned exactly whatever rotation mode a bone uses.
"""

from mathutils import Euler, Quaternion, Vector

from .. import action_fcurves
from .rigs import Pose


def rot_prop(pb):
    return {'QUATERNION': 'rotation_quaternion', 'AXIS_ANGLE': 'rotation_axis_angle'}.get(
        pb.rotation_mode, 'rotation_euler')


def path(name, prop):
    return f'pose.bones["{name}"].{prop}'


def out_roles(rig):
    """Roles the solver writes: every mapped role except the rig root (root motion stays the artist's)."""
    return [r for r in rig.map if r != 'root']


def _props(pb):
    return (('location', 3), (rot_prop(pb), 3 if pb.rotation_mode not in {'QUATERNION', 'AXIS_ANGLE'} else 4),
            ('scale', 3))


def fcurve_map(obj):
    ad = obj.animation_data
    if ad is None or ad.action is None:
        return {}
    return {(fc.data_path, fc.array_index): fc
            for fc in action_fcurves.list_fcurves(ad.action, action_fcurves.assigned_slot(ad))}


def capture(rig, frame=None):
    """Channel values of the written roles: from F-curves at ``frame``, or the current pose if None."""
    obj = rig.obj
    fcs = fcurve_map(obj) if frame is not None else {}
    out = {}
    for role in out_roles(rig):
        pb = obj.pose.bones[rig.map[role]]
        for prop, size in _props(pb):
            current = getattr(pb, prop)
            for i in range(size):
                fc = fcs.get((path(pb.name, prop), i))
                out[(pb.name, prop, i)] = fc.evaluate(frame) if fc else float(current[i])
    return out


def keyed_at(rig, frame):
    """True when any written role has a key on ``frame``."""
    for (p, _), fc in fcurve_map(rig.obj).items():
        if p.startswith('pose.bones["') and any(abs(k.co.x - frame) < 0.5 for k in fc.keyframe_points):
            name = p[len('pose.bones["'):].split('"]', 1)[0]
            if name in rig.role_of:
                return True
    return False


def _quat(pb, values):
    prop = rot_prop(pb)
    if prop == 'rotation_quaternion':
        return Quaternion(values).normalized()
    if prop == 'rotation_axis_angle':
        return Quaternion(Vector(values[1:]), values[0])
    return Euler(values, pb.rotation_mode).to_quaternion()


def to_pose(rig, chans):
    """Pose from channel values (unknown channels stay at rest)."""
    pose = Pose()
    root_loc = None
    for role in out_roles(rig):
        pb = rig.obj.pose.bones[rig.map[role]]
        get = lambda prop, n: [chans.get((pb.name, prop, i), 0.0) for i in range(n)]
        prop = rot_prop(pb)
        pose.rot[role] = _quat(pb, get(prop, 3 if prop == 'rotation_euler' else 4))
        loc, scl = Vector(get('location', 3)), Vector(get('scale', 3))
        if role == rig.ad.root:
            root_loc = loc
        elif loc.length > 1e-7:
            pose.loc[role] = loc
        if (scl - Vector((1, 1, 1))).length > 1e-6:
            pose.scl[role] = scl
    if root_loc is not None:
        pose.off = rig.root_off(rig.fk(pose), root_loc)
    return pose


def from_pose(rig, pose, prev=None):
    """Channel values for ``pose``; ``prev`` (last frame's values) keeps rotations continuous."""
    out = {}
    M = rig.fk(pose)
    for role in out_roles(rig):
        pb = rig.obj.pose.bones[rig.map[role]]
        n = pb.name
        if role == rig.ad.root:
            loc = rig.root_loc(M, pose.off)
        else:
            loc = pose.loc.get(role, Vector((0.0, 0.0, 0.0)))
        scl = pose.scl.get(role, Vector((1.0, 1.0, 1.0)))
        for i in range(3):
            out[(n, 'location', i)] = loc[i]
            out[(n, 'scale', i)] = scl[i]
        q = pose.rot.get(role, Quaternion()).normalized()
        prop = rot_prop(pb)
        if prop == 'rotation_quaternion':
            if prev is not None and sum(q[i] * prev.get((n, prop, i), 0.0) for i in range(4)) < 0.0:
                q = -q
            vals = tuple(q)
        elif prop == 'rotation_axis_angle':
            axis, angle = q.to_axis_angle()
            vals = (angle, axis.x, axis.y, axis.z)
        else:
            compat = Euler([prev.get((n, prop, i), 0.0) for i in range(3)], pb.rotation_mode) if prev else None
            vals = tuple(q.to_euler(pb.rotation_mode, compat) if compat else q.to_euler(pb.rotation_mode))
        for i, v in enumerate(vals):
            out[(n, prop, i)] = v
    return out


def write(obj, series, start, frames, interpolation='BEZIER', clear_range=None):
    """Key ``series`` ({channel: [value per frame index]}) at ``start + i`` for i in ``frames``.

    Existing keys of those channels inside ``clear_range`` (first, last frame) are removed first;
    scale channels of the written bones are cleared too so stale squash keys never survive.
    """
    lo, hi = clear_range or (start + frames[0], start + frames[-1])
    fcs = fcurve_map(obj)
    for (name, prop, idx), values in series.items():
        pb = obj.pose.bones[name]
        key = (path(name, prop), idx)
        fc = fcs.get(key)
        if prop == 'scale' and fc is None and all(abs(values[i] - 1.0) < 1e-6 for i in frames):
            continue
        if fc is None:
            getattr(pb, prop)[idx] = values[frames[0]]
            pb.keyframe_insert(data_path=prop, index=idx, frame=start + frames[0], group=name)
            fcs = fcurve_map(obj)
            fc = fcs.get(key)
            if fc is None:
                continue
        kps = fc.keyframe_points
        for kp in reversed(list(kps)):
            if lo - 0.5 <= kp.co.x <= hi + 0.5:
                kps.remove(kp, fast=True)
        n0 = len(kps)
        kps.add(len(frames))
        for j, i in enumerate(frames):
            kp = kps[n0 + j]
            kp.co = (start + i, values[i])
            kp.interpolation = interpolation
            kp.handle_left_type = kp.handle_right_type = 'AUTO_CLAMPED'
        fc.update()
