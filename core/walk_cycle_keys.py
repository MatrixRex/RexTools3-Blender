"""Turns the armature-space gait from ``walk_cycle`` into looping keys on real bones.

Each role's motion is absolute (armature space). Bones that sit under another animated role
(e.g. head under chest, or feet under the root bone) get only the difference, so the rig's
hierarchy never doubles a motion up. Every curve gets a Cycles modifier; curves that drift by a
fixed amount per loop (root motion) use Repeat with Offset.
"""

from mathutils import Quaternion, Vector

from . import action_fcurves
from . import walk_cycle as wc

OBJECT_MOTION_TAG = "rextools3_walk_object_motion"
_EPS = 1e-6


class RigBone:
    def __init__(self, obj, role, pbone):
        bone = pbone.bone
        self.role = role
        self.pbone = pbone
        self.head = bone.head_local.copy()
        frame_bone = bone if bone.use_local_location or bone.parent is None else bone.parent
        frame = frame_bone.matrix_local.to_3x3().normalized() if frame_bone else None
        self.loc_frame_inv = frame.inverted() if frame else None
        self.rot_frame = bone.matrix_local.to_3x3().normalized().to_quaternion()
        self.inherit_rotation = bone.use_inherit_rotation
        self.can_move = not bone.use_connect
        self.direction = (bone.tail_local - bone.head_local).normalized()
        self.parent_role = None


class WalkRig:
    """The role bones of one armature, their animated-ancestor links and space conversions."""

    def __init__(self, obj, roles, settings, bases=None):
        self.obj = obj
        self.s = settings
        self.bases = bases or {}   # role: (local location, local rotation) the walk is added to
        self.bones = {}
        for role, name in roles.items():
            pb = obj.pose.bones.get(name) if name else None
            if pb is not None:
                self.bones[role] = RigBone(obj, role, pb)
        if not settings.root_motion:
            self.bones.pop('root', None)
        by_name = {rb.pbone.name: rb for rb in self.bones.values()}
        for rb in self.bones.values():
            parent = rb.pbone.bone.parent
            while parent is not None and parent.name not in by_name:
                parent = parent.parent
            rb.parent_role = by_name[parent.name].role if parent else None
        # Root motion with no root bone moves the whole armature object.
        self.object_root = settings.root_motion and 'root' not in self.bones
        self._cache = {}

    def desired(self, role, t):
        rb = self.bones[role]
        arm_dir = rb.direction
        if role in self.bases:   # swing about the arm as posed, not as it sits at rest
            arm_dir = rb.rot_frame @ (self.bases[role][1] @ Vector((0.0, 1.0, 0.0)))
        pose = wc.evaluate(self.s, role, t, arm_dir=arm_dir)
        loc = pose.loc if rb.can_move else None
        return loc, pose.rot

    def effective(self, role, t):
        """(displacement, rotation) the bone ends up with, in armature space."""
        key = (role, t)
        if key in self._cache:
            return self._cache[key]
        rb = self.bones[role]
        d_par, r_par, h_par = self._parent_state(rb, t)
        follow = h_par + d_par + r_par @ (rb.head - h_par)
        loc, rot = self.desired(role, t)
        eff_rot = rot if rot is not None else (r_par if rb.inherit_rotation else Quaternion())
        eff_head = rb.head + loc if loc is not None else follow
        result = (eff_head - rb.head, eff_rot)
        self._cache[key] = result
        return result

    def _parent_state(self, rb, t):
        if rb.parent_role is not None:
            d, r = self.effective(rb.parent_role, t)
            return d, r, self.bones[rb.parent_role].head
        d = wc.root_offset(self.s, t) if self.object_root else Vector()
        return d, Quaternion(), Vector()

    def local(self, role, t):
        """(location, rotation quaternion) channel values, either may be None."""
        rb = self.bones[role]
        d_par, r_par, h_par = self._parent_state(rb, t)
        follow = h_par + d_par + r_par @ (rb.head - h_par)
        loc, rot = self.desired(role, t)
        r_inv = r_par.inverted() if rb.inherit_rotation else Quaternion()
        loc_local = None
        if loc is not None and rb.loc_frame_inv is not None:
            loc_local = rb.loc_frame_inv @ (r_inv @ (rb.head + loc - follow))
        rot_local = None
        if rot is not None:
            arm_rot = r_inv @ rot
            rot_local = rb.rot_frame.inverted() @ arm_rot @ rb.rot_frame
        base = self.bases.get(role)
        if base is not None:
            # The walk is an armature-axis rotation applied after the base pose.
            if loc_local is not None:
                loc_local = loc_local + base[0]
            if rot_local is not None:
                rot_local = rot_local @ base[1]
        return loc_local, rot_local


# --- keying -------------------------------------------------------------------------------

def _bone_path(pb, prop):
    return f'pose.bones["{pb.name}"].{prop}'


def _rotation_prop(pb):
    mode = pb.rotation_mode
    if mode == 'QUATERNION':
        return 'rotation_quaternion'
    if mode == 'AXIS_ANGLE':
        return 'rotation_axis_angle'
    return 'rotation_euler'


def _rotation_values(pb, quats):
    """Per-key channel values for the bone's rotation mode, kept continuous."""
    mode = pb.rotation_mode
    out = []
    prev = None
    for q in quats:
        if mode == 'QUATERNION':
            q = q.copy()
            if prev is not None and q.dot(prev) < 0.0:
                q.negate()
            prev = q
            out.append(tuple(q))
        elif mode == 'AXIS_ANGLE':
            axis, angle = q.to_axis_angle()
            out.append((angle, axis.x, axis.y, axis.z))
        else:
            e = q.to_euler(mode, prev) if prev is not None else q.to_euler(mode)
            prev = e
            out.append(tuple(e))
    return out


def _fcurves(obj):
    ad = obj.animation_data
    if ad is None or ad.action is None:
        return None
    return action_fcurves.get_fcurves(ad.action, action_fcurves.assigned_slot(ad))


def _find_fcurve(obj, path, index):
    for fc in action_fcurves.list_fcurves(obj.animation_data.action,
                                          action_fcurves.assigned_slot(obj.animation_data)):
        if fc.data_path == path and fc.array_index == index:
            return fc
    return None


def clear_channels(obj, paths):
    fcurves = _fcurves(obj)
    if fcurves is None:
        return
    for fc in [fc for fc in fcurves if fc.data_path in paths]:
        fcurves.remove(fc)


def _write_channel(obj, owner, prop, index, path, group, frames, values, linear):
    """Key one float channel. ``owner.prop[index]`` must be keyable (pose bone or object)."""
    getattr(owner, prop)[index] = values[0]
    owner.keyframe_insert(data_path=prop, index=index, frame=frames[0], group=group)
    fc = _find_fcurve(obj, path, index)
    if fc is None:
        return False
    fc.keyframe_points.clear()
    for f, v, lin in zip(frames, values, linear):
        kp = fc.keyframe_points.insert(f, v, options={'FAST'})
        kp.interpolation = 'LINEAR' if lin else 'BEZIER'
        kp.handle_left_type = kp.handle_right_type = 'AUTO_CLAMPED'
    for mod in [m for m in fc.modifiers if m.type == 'CYCLES']:
        fc.modifiers.remove(mod)
    cyc = fc.modifiers.new('CYCLES')
    drift = abs(values[-1] - values[0]) > 1e-5
    cyc.mode_before = cyc.mode_after = 'REPEAT_OFFSET' if drift else 'REPEAT'
    fc.update()
    return True


def _frames_for(times, start, length):
    """Integer frames for the keys plus the closing key one cycle later; drops duplicates."""
    frames, picked, seen = [], [], set()
    for t, lin in times:
        f = start + int(round(t * length))
        if f in seen or f >= start + length:
            continue
        seen.add(f)
        frames.append(f)
        picked.append(((f - start) / length, lin))   # sample at the frame itself: no rounding drift
    frames.append(frames[0] + length)
    picked.append((picked[0][0] + 1.0, picked[0][1]))
    return frames, picked


def key_role(rig, role, start, length, times=None):
    """Write all keys for one role. Returns the number of channels keyed."""
    rb = rig.bones[role]
    pb = rb.pbone
    frames, picked = _frames_for(times if times is not None else wc.key_times(rig.s, role), start, length)
    samples = [rig.local(role, t) for t, _ in picked]
    linear = [lin for _, lin in picked]
    keyed = 0

    locs = [s[0] for s in samples]
    if locs[0] is not None:
        path = _bone_path(pb, "location")
        for i in range(3):
            if pb.lock_location[i]:
                continue
            values = [v[i] for v in locs]
            if max(abs(v) for v in values) < _EPS:
                continue
            axis_linear = [lin is True or (lin == 'Z' and i == 2) for lin in linear]
            keyed += _write_channel(rig.obj, pb, "location", i, path, pb.name, frames, values,
                                    axis_linear)

    rots = [s[1] for s in samples]
    if rots[0] is not None and any(abs(q.angle) > _EPS for q in rots):
        prop = _rotation_prop(pb)
        path = _bone_path(pb, prop)
        values = _rotation_values(pb, rots)
        rot_linear = [False] * len(values)
        for i in range(len(values[0])):
            keyed += _write_channel(rig.obj, pb, prop, i, path, pb.name, frames,
                                    [v[i] for v in values], rot_linear)
    return keyed


def key_object_root(rig, start, length):
    """Root motion on the armature object itself (no root bone assigned)."""
    obj = rig.obj
    base = obj.location.copy()
    to_parent = obj.matrix_basis.to_3x3()
    frames = [start, start + length]
    values = [base, base + to_parent @ wc.root_offset(rig.s, 1.0)]
    keyed = 0
    for i in range(3):
        vals = [v[i] for v in values]
        if abs(vals[1] - vals[0]) < _EPS:
            continue
        keyed += _write_channel(obj, obj, "location", i, "location", "Object Transforms",
                                frames, vals, [True, True])
    obj.location = base
    if obj.animation_data and obj.animation_data.action:
        obj.animation_data.action[OBJECT_MOTION_TAG] = True
    return keyed


def reset_role_channels(rig, roles):
    """Back to rest, or to the base pose when there is one (channels the walk doesn't key stay there)."""
    for role in roles:
        rb = rig.bones.get(role)
        if rb is None:
            continue
        pb = rb.pbone
        loc, rot = rig.bases.get(role, (Vector(), Quaternion()))
        pb.location = loc
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.rotation_axis_angle = (0.0, 0.0, 1.0, 0.0)
        set_pose_rotation(pb, rot)


def role_paths(pbones):
    paths = set()
    for pb in pbones:
        for prop in ("location", "rotation_quaternion", "rotation_euler", "rotation_axis_angle"):
            paths.add(_bone_path(pb, prop))
    return paths


# --- tail and wings -----------------------------------------------------------------------

def deepest_chain(bone):
    """``bone`` and the longest run of descendants below it (the main tail or wing line)."""
    def depth(b):
        return 1 + max((depth(c) for c in b.children), default=0)
    chain = [bone]
    while bone.children:
        bone = max(bone.children, key=depth)
        chain.append(bone)
    return chain


BASE_POSE_PROP = "_rextools3_walk_base"   # leading underscore: hidden from the UI


def _pose_quaternion(pb):
    mode = pb.rotation_mode
    if mode == 'QUATERNION':
        return pb.rotation_quaternion.normalized()
    if mode == 'AXIS_ANGLE':
        angle, x, y, z = pb.rotation_axis_angle
        return Quaternion(Vector((x, y, z)), angle)
    return pb.rotation_euler.to_quaternion()


def _keyed_quaternion(obj, pb, frame):
    """The bone's rotation as its F-curves give it at ``frame``, or None when it has no keys."""
    prop = _rotation_prop(pb)
    path = _bone_path(pb, prop)
    size = 3 if prop == 'rotation_euler' else 4
    fcs = [_find_fcurve(obj, path, i) for i in range(size)] if _fcurves(obj) is not None else []
    if not fcs or not any(fcs):
        return None
    current = list(getattr(pb, prop))
    vals = [fc.evaluate(frame) if fc else current[i] for i, fc in enumerate(fcs)]
    if prop == 'rotation_quaternion':
        return Quaternion(vals).normalized()
    if prop == 'rotation_axis_angle':
        return Quaternion(Vector(vals[1:]), vals[0])
    from mathutils import Euler
    return Euler(vals, pb.rotation_mode).to_quaternion()


def capture_base_poses(obj, names, frame):
    """Base pose per chain bone for additive tail/wing motion; also stores it on the bone.

    First run: the bone's current pose. Later runs: the stored base, shifted by any unkeyed tweak
    made at ``frame`` (current pose vs. what the keys give), so what you see there is kept.
    """
    bases = {}
    for name in names:
        pb = obj.pose.bones[name]
        current = _pose_quaternion(pb)
        stored = pb.get(BASE_POSE_PROP)
        keyed = _keyed_quaternion(obj, pb, frame) if stored is not None else None
        if stored is not None and keyed is not None:
            base = current @ keyed.inverted() @ Quaternion(stored)
        else:
            base = current
        base.normalize()
        pb[BASE_POSE_PROP] = tuple(base)
        bases[name] = base
    return bases


def set_pose_rotation(pb, q):
    mode = pb.rotation_mode
    if mode == 'QUATERNION':
        pb.rotation_quaternion = q
    elif mode == 'AXIS_ANGLE':
        axis, angle = q.to_axis_angle()
        pb.rotation_axis_angle = (angle, axis.x, axis.y, axis.z)
    else:
        pb.rotation_euler = q.to_euler(mode)


BASE_LOC_PROP = "_rextools3_walk_base_loc"


def _keyed_location(obj, pb, frame):
    path = _bone_path(pb, "location")
    fcs = [_find_fcurve(obj, path, i) for i in range(3)] if _fcurves(obj) is not None else []
    if not any(fcs):
        return None
    return Vector([fc.evaluate(frame) if fc else pb.location[i] for i, fc in enumerate(fcs)])


def _has_walk_keys(obj, pb):
    if _fcurves(obj) is None:
        return False
    paths = {_bone_path(pb, prop) for prop in ("location", "rotation_quaternion", "rotation_euler",
                                                "rotation_axis_angle")}
    return any(fc.data_path in paths and any(m.type == 'CYCLES' for m in fc.modifiers)
               for fc in action_fcurves.list_fcurves(obj.animation_data.action,
                                                     action_fcurves.assigned_slot(obj.animation_data)))


def capture_role_bases(obj, names, frame):
    """(location, rotation) base pose per bone the walk is added on top of; also stored on the bone.

    First run: the bone's current pose. Later runs: the stored base, shifted by any unkeyed tweak
    made at ``frame`` (current pose vs. what the keys give), so what you see there is kept.
    """
    bases = {}
    for name in names:
        pb = obj.pose.bones[name]
        cur_rot = _pose_quaternion(pb)
        cur_loc = Vector(pb.location)
        stored_rot, stored_loc = pb.get(BASE_POSE_PROP), pb.get(BASE_LOC_PROP)
        rot, loc = cur_rot, cur_loc
        if stored_rot is None and stored_loc is None and _has_walk_keys(obj, pb):
            # Keys from an earlier cycle: only ignore the evaluated pose on bones the user
            # did not pose away from the keyed curve at this frame.
            keyed_rot = _keyed_quaternion(obj, pb, frame)
            if keyed_rot is not None and cur_rot.rotation_difference(keyed_rot).angle < 1e-3:
                rot = Quaternion()
            keyed_loc = _keyed_location(obj, pb, frame)
            if keyed_loc is not None and (cur_loc - keyed_loc).length < 1e-4:
                loc = Vector()
        if stored_rot is not None:
            keyed = _keyed_quaternion(obj, pb, frame)
            if keyed is not None:
                rot = Quaternion(stored_rot) @ keyed.inverted() @ cur_rot
        if stored_loc is not None:
            keyed = _keyed_location(obj, pb, frame)
            if keyed is not None:
                loc = Vector(stored_loc) + (cur_loc - keyed)
        rot.normalize()
        pb[BASE_POSE_PROP] = tuple(rot)
        pb[BASE_LOC_PROP] = tuple(loc)
        bases[name] = (loc, rot)
    return bases


def forget_role_bases(obj, names):
    for name in names:
        pb = obj.pose.bones.get(name)
        if pb is None:
            continue
        for prop in (BASE_POSE_PROP, BASE_LOC_PROP):
            if prop in pb:
                del pb[prop]


def rotation_paths(pbones):
    return {_bone_path(pb, _rotation_prop(pb)) for pb in pbones}


def clear_base_poses(obj, names):
    """Forget stored bases and return the bones to their rest rotation."""
    clear_channels(obj, rotation_paths([obj.pose.bones[n] for n in names]))
    for name in names:
        pb = obj.pose.bones[name]
        if BASE_POSE_PROP in pb:
            del pb[BASE_POSE_PROP]
        set_pose_rotation(pb, Quaternion())


def key_chain(obj, names, rotation_at, delay, start, length, bases=None, times=None):
    """Key FK rotations on a chain, on top of ``bases`` (name: local quaternion) when given.

    ``rotation_at(i, n, t)`` gives the armature-axis rotation of segment ``i`` of ``n``.
    ``times`` replaces the default key times (``[(t, linear)]``).
    """
    from . import walk_cycle_appendages as wca
    n = len(names)
    keyed = 0
    for i, name in enumerate(names):
        pb = obj.pose.bones[name]
        base = (bases or {}).get(name, Quaternion())
        frame = pb.bone.matrix_local.to_3x3().normalized().to_quaternion()
        frame_inv = frame.inverted()
        frames, picked = _frames_for(times if times is not None else wca.chain_key_times(delay, i, n),
                                     start, length)
        deltas = [frame_inv @ rotation_at(i, n, t) @ frame for t, _ in picked]
        if not any(abs(q.angle) > _EPS for q in deltas):
            set_pose_rotation(pb, base)
            continue
        quats = [base @ d for d in deltas]
        prop = _rotation_prop(pb)
        path = _bone_path(pb, prop)
        values = _rotation_values(pb, quats)
        for c in range(len(values[0])):
            keyed += _write_channel(obj, pb, prop, c, path, pb.name, frames,
                                    [v[c] for v in values], [False] * len(values))
    return keyed
