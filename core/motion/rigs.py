"""Rig model for the motion engine: bone map, rest data, a small FK evaluator and the body frame.

A rig *adapter* describes one rig type (roles, legs for foot lock, spring chains, masses). Only the
humanoid exists today; a crab would add an adapter with eight legs and its own pose library.

Spaces: everything is armature space. ``Pose.rot`` holds bone *basis* quaternions per role,
``Pose.off`` the root role's (pelvis) offset from its rest head in armature space. The body frame
``B`` maps canonical character axes (X = character's left, Y = back, Z = up) to armature space,
so poses are written once and work for Mixamo, Rigify-like and Rex rigs alike.
"""

from mathutils import Matrix, Quaternion, Vector

from .. import humanoid_map


class Pose:
    """``aux`` holds extra interpolated transforms, e.g. ``aux['weapon'] = (loc, quat)``: the weapon
    relative to its anchor bone, re-attached after the body stages."""
    __slots__ = ('rot', 'off', 'loc', 'scl', 'aux')

    def __init__(self, rot=None, off=None, loc=None, scl=None, aux=None):
        self.rot = dict(rot or {})
        self.off = Vector(off) if off is not None else Vector((0.0, 0.0, 0.0))
        self.loc = dict(loc or {})
        self.scl = dict(scl or {})
        self.aux = dict(aux or {})

    def copy(self):
        return Pose({k: q.copy() for k, q in self.rot.items()}, self.off.copy(),
                    {k: v.copy() for k, v in self.loc.items()}, {k: v.copy() for k, v in self.scl.items()},
                    {k: (a.copy(), b.copy()) for k, (a, b) in self.aux.items()})


class Humanoid:
    id = 'humanoid'
    root = 'pelvis'
    spine = ('spine', 'chest', 'neck', 'head')
    legs = {'l': ('thigh_l', 'shin_l', 'foot_l'), 'r': ('thigh_r', 'shin_r', 'foot_r')}
    arms = {'l': ('upper_arm_l', 'forearm_l', 'hand_l'), 'r': ('upper_arm_r', 'forearm_r', 'hand_r')}
    chains = {'spine': ('spine', 'chest'), 'head': ('neck', 'head'),
              'arm_l': ('shoulder_l', 'upper_arm_l', 'forearm_l', 'hand_l'),
              'arm_r': ('shoulder_r', 'upper_arm_r', 'forearm_r', 'hand_r')}
    groups = {'arms': ('arm_l', 'arm_r')}
    squash = 'spine'
    smear = (('hand_l', 'forearm_l'), ('hand_r', 'forearm_r'), ('foot_l', 'shin_l'), ('foot_r', 'shin_r'))
    mass = {'pelvis': .14, 'spine': .10, 'chest': .20, 'neck': .02, 'head': .08,
            'shoulder_l': .01, 'shoulder_r': .01, 'upper_arm_l': .028, 'upper_arm_r': .028,
            'forearm_l': .016, 'forearm_r': .016, 'hand_l': .006, 'hand_r': .006,
            'thigh_l': .10, 'thigh_r': .10, 'shin_l': .046, 'shin_r': .046, 'foot_l': .015, 'foot_r': .015}
    # Joint ranges for QC, degrees: (parent role, child role, max bend) - hinge joints also check reverse bend.
    hinges = (('thigh_l', 'shin_l', 155), ('thigh_r', 'shin_r', 155),
              ('upper_arm_l', 'forearm_l', 160), ('upper_arm_r', 'forearm_r', 160))
    cones = (('pelvis', 'spine', 60), ('spine', 'chest', 60), ('chest', 'neck', 60), ('neck', 'head', 70))

    def mapping(self, obj, override=None):
        from .. import walk_cycle_autofill
        info = walk_cycle_autofill.rex_info(obj)
        found = dict(info['mapping']) if info and info.get('mapping') else humanoid_map.detect_mapping(obj)
        found.update(override or {})
        if 'weapon' in obj.data.bones and 'rex_motion_weapon' in obj:
            found.setdefault('weapon', 'weapon')
        mapping = {r: n for r, n in found.items() if n and n in obj.data.bones}
        missing = [r for r in ('pelvis',) + self.legs['l'] + self.legs['r'] if r not in mapping]
        if missing:
            raise ValueError('Bone map is missing ' + ', '.join(missing) + ' (add them under "map" in the spec)')
        return mapping

    def body_frame(self, rig):
        """3x3 matrix: canonical (left, back, up) columns in armature space."""
        def mean(roles):
            pts = [rig.rest_head(r) for r in roles if r in rig.map]
            return sum(pts, Vector()) / len(pts) if pts else None

        top = mean(('head',)) or mean(('neck', 'chest', 'spine'))
        up = (top - rig.rest_head('pelvis')) if top is not None else Vector((0, 0, 1))
        left = mean(('thigh_l', 'upper_arm_l')) - mean(('thigh_r', 'upper_arm_r'))
        up.normalize()
        left = (left - up * left.dot(up)).normalized()
        back = up.cross(left).normalized()
        return Matrix((left, back, up)).transposed()


ADAPTERS = {'humanoid': Humanoid()}


def adapter(rig_id):
    if rig_id not in ADAPTERS:
        raise ValueError(f'Unknown rig {rig_id!r}; available: {", ".join(ADAPTERS)}')
    return ADAPTERS[rig_id]


class RigModel:
    def __init__(self, obj, ad, mapping):
        self.obj, self.ad, self.map = obj, ad, dict(mapping)
        self.role_of = {n: r for r, n in self.map.items()}
        bones = obj.data.bones
        needed = set()
        for name in self.map.values():
            b = bones[name]
            while b is not None:
                needed.add(b.name)
                b = b.parent

        def depth(name):
            d, b = 0, bones[name]
            while b.parent is not None:
                d, b = d + 1, b.parent
            return d

        self.order = sorted(needed, key=lambda n: (depth(n), n))
        self.parent = {n: (bones[n].parent.name if bones[n].parent else None) for n in self.order}
        self.rest = {n: bones[n].matrix_local.copy() for n in self.order}
        self.rel = {n: (self.rest[p].inverted() @ self.rest[n] if p else self.rest[n].copy())
                    for n, p in self.parent.items()}
        self.length = {n: bones[n].length for n in self.order}
        self.static = {n: obj.pose.bones[n].matrix_basis.copy() for n in self.order if n not in self.role_of}
        self.F = {r: self.rest[n].to_quaternion() for r, n in self.map.items()}
        self.B = ad.body_frame(self)
        self.Bq = self.B.to_quaternion()
        self.left, self.back, self.up = (self.B.col[i].copy() for i in range(3))
        self.fwd = -self.back
        s = obj.matrix_world.to_scale()
        self.world_scale = max((abs(s.x) + abs(s.y) + abs(s.z)) / 3.0, 1e-6)   # metres per armature unit
        legs = [sum(self.length[self.map[r]] for r in chain[:2]) for chain in ad.legs.values()]
        self.leg_len = sum(legs) / len(legs)

    # --- rest data -------------------------------------------------------------------------
    def order_roles(self):
        """Mapped roles, parents before children."""
        return [self.role_of[n] for n in self.order if n in self.role_of]

    def has(self, role):
        return role in self.map

    def rest_head(self, role):
        return self.rest[self.map[role]].translation.copy()

    def bone_len(self, role):
        return self.length[self.map[role]]

    # --- conversions -----------------------------------------------------------------------
    def canon(self, v):
        """Canonical (left, back, up) vector to armature space."""
        return self.B @ Vector(v)

    def sem_basis(self, role, r_canon):
        """Basis quaternion for a rotation given about canonical axes, relative to the parent."""
        r_arm = self.Bq @ r_canon @ self.Bq.inverted()
        f = self.F[role]
        return f.inverted() @ r_arm @ f

    def parent_frame(self, M, name):
        """Matrix of ``name`` with an identity basis under its posed parent."""
        p = self.parent[name]
        return M[p] @ self.rel[name] if p else self.rel[name].copy()

    def root_loc(self, M, off):
        """Basis location for the root role giving armature-space offset ``off`` from rest."""
        mp = self.parent_frame(M, self.map[self.ad.root])
        return mp.inverted() @ (mp.translation + off)

    def root_off(self, M, loc):
        mp = self.parent_frame(M, self.map[self.ad.root])
        return mp @ Vector(loc) - mp.translation

    # --- forward kinematics ----------------------------------------------------------------
    def basis(self, name, pose, mp=None):
        role = self.role_of.get(name)
        if role is None:
            return self.static[name]
        if role == self.ad.root:
            t = mp.inverted() @ (mp.translation + pose.off)
        else:
            t = pose.loc.get(role)
        m = pose.rot.get(role, Quaternion()).normalized().to_matrix().to_4x4()
        s = pose.scl.get(role)
        if s is not None:
            m = m @ Matrix.Diagonal((s[0], s[1], s[2], 1.0))
        if t is not None:
            m.translation = t
        return m

    def fk(self, pose):
        M = {}
        for n in self.order:
            mp = self.parent_frame(M, n)
            M[n] = mp @ self.basis(n, pose, mp)
        return M

    def head(self, M, role):
        return M[self.map[role]].translation.copy()

    def tail(self, M, role):
        n = self.map[role]
        return M[n] @ Vector((0.0, self.length[n], 0.0))

    def direction(self, M, role):
        return (self.tail(M, role) - self.head(M, role)).normalized()

    def com(self, M, extra=()):
        """Centre of mass; ``extra`` adds (point, mass share) pairs such as a held weapon."""
        total, acc = 0.0, Vector()
        for role, w in self.ad.mass.items():
            if role in self.map:
                acc += (self.head(M, role) + self.tail(M, role)) * (0.5 * w)
                total += w
        for point, w in extra:
            acc += point * w
            total += w
        return acc / max(total, 1e-9)

    def world_rot(self, M, role):
        return M[self.map[role]].to_quaternion().normalized()

    def parent_rot(self, M, role):
        n = self.map[role]
        return self.parent_frame(M, n).to_quaternion().normalized()

    def aim_basis(self, M, role, direction):
        """Basis rotation pointing the bone along armature ``direction`` (swing from rest-in-parent)."""
        local = self.parent_frame(M, self.map[role]).to_3x3().inverted_safe() @ Vector(direction)
        return Vector((0.0, 1.0, 0.0)).rotation_difference(local.normalized())

    def flat(self, v):
        """Horizontal part (perpendicular to body up)."""
        return v - self.up * v.dot(self.up)
