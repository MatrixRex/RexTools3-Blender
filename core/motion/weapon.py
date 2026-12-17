"""Weapon model for the motion engine, read from the weapon mesh: frame, grips, mass, balance point.

Convention: the weapon is modelled pointing along its longest axis, tip towards the negative end of that
world axis (a weapon lying in front of a character that faces -Y points -Y), top towards world +Z.
``tip``/``hold``/``carry``/grip positions can be overridden in the spec.

Frame (armature space, a 4x4): origin = main grip, Y = towards the tip, Z = weapon top, X = Y x Z.
Grips are stored in that frame: point + the axis the hand wraps around.
"""

import math

import bmesh
from mathutils import Matrix, Vector

BINS = 24
HEFT_TO_MASS = 30.0   # heft 0.0086 (the boss cannon) ~ a quarter of the body's mass
TWO_HANDED = 0.007    # heft above this needs both hands


def _world_verts(obj):
    return [obj.matrix_world @ v.co for v in obj.data.vertices]


def _volume_com(obj, res=22):
    """(volume, centre of mass) in world space by grid sampling: a point is inside when rays along
    +X, +Y and +Z (majority) cross the surface an odd number of times. Works on open or overlapping
    meshes, where a signed-volume sum does not."""
    from mathutils.bvhtree import BVHTree
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.transform(obj.matrix_world)
    tree = BVHTree.FromBMesh(bm)
    pts = [v.co.copy() for v in bm.verts]
    bm.free()
    lo = Vector(min(p[i] for p in pts) for i in range(3))
    hi = Vector(max(p[i] for p in pts) for i in range(3))
    size = hi - lo
    step = max(size) / res
    dirs = (Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1)))

    def crossings(p, d):
        n, o = 0, p.copy()
        for _ in range(64):
            hit = tree.ray_cast(o, d)
            if hit[0] is None:
                break
            n += 1
            o = hit[0] + d * 1e-5
        return n

    inside, acc = 0, Vector()
    counts = [max(1, int(size[i] / step) + 1) for i in range(3)]
    for ix in range(counts[0]):
        for iy in range(counts[1]):
            for iz in range(counts[2]):
                p = lo + Vector(((ix + 0.5) * step, (iy + 0.5) * step, (iz + 0.5) * step))
                if sum(crossings(p, d) % 2 for d in dirs) >= 2:
                    inside += 1
                    acc += p
    if not inside:
        return size.x * size.y * size.z * 0.35, (lo + hi) * 0.5
    return inside * step ** 3, acc / inside


def body_volume(mesh_obj):
    return _volume_com(mesh_obj)[0]


class Weapon:
    """Measured weapon. All points in world space at analysis time; ``frame_world`` maps the weapon
    frame (origin main grip) to world."""

    def __init__(self, obj, char_height, char_volume, over=None):
        over = over or {}
        self.obj = obj
        pts = _world_verts(obj)
        lo = Vector(min(p[i] for p in pts) for i in range(3))
        hi = Vector(max(p[i] for p in pts) for i in range(3))
        size = hi - lo
        long_i = max(range(3), key=lambda i: size[i])
        axis = Vector((0, 0, 0))
        axis[long_i] = -1.0 if over.get('tip', '-') == '-' else 1.0   # towards the tip
        up = Vector((0, 0, 1)) if long_i != 2 else Vector((0, -1, 0))
        side = axis.cross(up)
        self.axis, self.up, self.side = axis, up, side
        butt_s = min(p.dot(axis) for p in pts)
        tip_s = max(p.dot(axis) for p in pts)
        self.length = tip_s - butt_s
        centre = (lo + hi) * 0.5
        self.profile = []
        for i in range(BINS):   # from the butt (t 0) to the tip (t 1)
            a = butt_s + self.length * i / BINS
            b = butt_s + self.length * (i + 1) / BINS
            sel = [p for p in pts if a <= p.dot(axis) <= b]
            if not sel:
                self.profile.append(None)
                continue
            w = [p.dot(side) for p in sel]
            h = [p.dot(up) for p in sel]
            self.profile.append({'t': (i + 0.5) / BINS, 'w': max(w) - min(w), 'lo': min(h), 'hi': max(h),
                                 'mid_w': (max(w) + min(w)) * 0.5, 'mid_h': (max(h) + min(h)) * 0.5})
        self.butt_s = butt_s
        # Slab volume from the cross-section profile (robust for thin blades and open meshes); weapons are
        # metal, a few times denser than the body. COM from the slabs too.
        slab = self.length / BINS
        vols = [(b['w'] * (b['hi'] - b['lo']) * slab * 0.6 if b else 0.0) for b in self.profile]
        vol = sum(vols)
        com_t = sum(v * (i + 0.5) / BINS for i, v in enumerate(vols)) / max(vol, 1e-12)
        com = self.axis * (butt_s + com_t * self.length) + self.side * centre.dot(self.side) + self.up * centre.dot(self.up)
        self.volume = vol
        # Heft: weapon volume against the character's height cubed (stylised bodies are too thin to
        # compare volumes with). ``mass`` is that heft as a share of body mass, for balance.
        self.heft = vol / max(char_height, 1e-6) ** 3
        self.mass = min(0.6, self.heft * HEFT_TO_MASS)
        self.com_t = (com.dot(axis) - butt_s) / self.length
        self.com = com
        self.rel_length = self.length / char_height
        filled = [b for b in self.profile if b]
        thin = sum(1 for b in filled if b['w'] < 0.12 * self.length) / max(len(filled), 1)
        self.kind = over.get('kind') or ('blade' if thin > 0.55 else 'gun')
        two = self.heft > TWO_HANDED
        self.hold = over.get('hold') or ('two' if two else 'one')
        self.carry = over.get('carry') or ('hip' if self.hold == 'two' else 'low' if self.kind == 'blade' else 'raised')
        self.grips = self._grips(over)
        g = self.grips['main']['point']
        self.frame_world = Matrix((side, axis, up)).transposed().to_4x4()
        self.frame_world.translation = g

    # --- grips ---------------------------------------------------------------------------
    def _point(self, t, h):
        b = self._bin(t)
        s = self.butt_s + t * self.length
        return self.axis * s + self.side * (b['mid_w'] if b else 0.0) + self.up * h + self._perp_origin()

    def _perp_origin(self):
        return Vector()

    def _bin(self, t):
        i = min(BINS - 1, max(0, int(t * BINS)))
        for d in range(BINS):
            for j in (i - d, i + d):
                if 0 <= j < BINS and self.profile[j]:
                    return self.profile[j]
        return None

    def _barrel(self):
        """(median underside, median depth) over the bins."""
        filled = [b for b in self.profile if b]
        los = sorted(b['lo'] for b in filled)
        depths = sorted(b['hi'] - b['lo'] for b in filled)
        return los[len(los) // 2], depths[len(depths) // 2]

    def _grips(self, over):
        grips = {}
        low, depth = self._barrel()
        rear = [b for b in self.profile[2:int(BINS * 0.45)] if b]   # skip the butt cap / pommel
        main = None
        if self.hold == 'two':
            # A grip hanging under the rear part of the body (bazooka / cannon style).
            hanging = [b for b in self.profile[:int(BINS * 0.7)] if b and b['lo'] < low - 0.3 * depth]
            if hanging:
                t = sum(b['t'] for b in hanging) / len(hanging)
                lo_h = min(b['lo'] for b in hanging)
                main = {'t': t, 'h': (lo_h + low) * 0.5, 'wrap': 'up', 'style': 'pistol'}
        if main is None:
            b = min(rear, key=lambda b: max(b['w'], b['hi'] - b['lo'])) if rear else self._bin(0.1)
            main = {'t': b['t'], 'h': b['mid_h'], 'wrap': 'axis', 'style': 'handle'}
        if 'main' in over:
            main['t'] = float(over['main'])
        grips['main'] = main
        if self.hold == 'two':
            t = min(0.9, max(main['t'] + 0.2, self.com_t + 0.18))
            if 'off' in over:
                t = float(over['off'])
            b = self._bin(t)
            grips['off'] = {'t': t, 'h': min(b['lo'], low) if b else low, 'wrap': 'axis', 'style': 'support'}
        for g in grips.values():
            g['point'] = self._point(g['t'], g['h'])
        return grips

    def local(self, point):
        """World point -> weapon frame."""
        return self.frame_world.inverted() @ point

    def summary(self):
        return {'hold': self.hold, 'kind': self.kind, 'carry': self.carry, 'mass': round(self.mass, 3),
                'heft': round(self.heft, 4),
                'length_rel': round(self.rel_length, 2), 'com_t': round(self.com_t, 2),
                'grips': {k: round(g['t'], 2) for k, g in self.grips.items()}}


def wrap_axis(weapon_frame, grip):
    """Armature-space axis the hand wraps around for ``grip`` given the weapon frame (3x3)."""
    if grip['wrap'] == 'up':
        return (weapon_frame @ Vector((0, 0, 1))).normalized()
    return (weapon_frame @ Vector((0, 1, 0))).normalized()


def angle_between(a, b):
    return math.degrees(a.angle(b, 0.0))


# --- rig setup ---------------------------------------------------------------------------------

PROP = 'rex_motion_weapon'
BONE = 'weapon'


def setup(context, rig_obj, weapon_obj, body_obj=None, over=None):
    """Add a ``weapon`` bone under the rig root at the weapon's main grip, parent the weapon mesh to
    it and store the measured weapon (grips in the bone's frame) on the rig as JSON.

    The motion engine keys this bone and solves the hands onto the grips every frame.
    """
    import json
    import bpy
    height = (body_obj.dimensions.z if body_obj else rig_obj.dimensions.z)
    vol = body_volume(body_obj) if body_obj else height ** 3 * 0.03
    w = Weapon(weapon_obj, height, vol, over)
    to_arm = rig_obj.matrix_world.inverted()
    frame = to_arm @ w.frame_world
    root = next((b.name for b in rig_obj.data.bones if b.name == 'root'), None)
    old = rig_obj.mode
    context.view_layer.objects.active = rig_obj
    bpy.ops.object.mode_set(mode='EDIT')
    eb = rig_obj.data.edit_bones
    bone = eb.get(BONE) or eb.new(BONE)
    bone.head = (0, 0, 0)
    bone.tail = (0, max(w.length * 0.4, 0.05), 0)
    bone.matrix = frame
    bone.parent = eb[root] if root else None
    bone.use_deform = False
    bpy.ops.object.mode_set(mode='POSE')
    pb = rig_obj.pose.bones[BONE]
    pb.rotation_mode = 'QUATERNION'
    pb.matrix_basis = Matrix.Identity(4)
    context.view_layer.update()
    world = weapon_obj.matrix_world.copy()
    weapon_obj.parent = rig_obj
    weapon_obj.parent_type = 'BONE'
    weapon_obj.parent_bone = BONE
    weapon_obj.matrix_world = world
    inv = w.frame_world.inverted()
    data = {'hold': w.hold, 'kind': w.kind, 'carry': w.carry, 'mass': w.mass, 'heft': w.heft,
            'length': w.length,
            'com': list(inv @ w.com),
            'grips': {k: {'point': list(inv @ g['point']), 'wrap': g['wrap'], 'style': g['style'], 't': g['t']}
                      for k, g in w.grips.items()},
            'build': min(1.0, max(0.0, (vol / height ** 3 - 0.025) / 0.03)), 'mesh': weapon_obj.name}
    rig_obj[PROP] = json.dumps(data)
    bpy.ops.object.mode_set(mode=old if old != 'EDIT' else 'POSE')
    return data


def stored(rig_obj):
    import json
    raw = rig_obj.get(PROP)
    return json.loads(raw) if raw else None
