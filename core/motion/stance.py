"""Stance solver: a pose built from the body and the weapon, not from a fixed library.

What decides the pose:
* **body build** (0 skinny .. 1 heavy, from mesh volume / height^3): stance width, knee bend, hunch,
  breathing depth;
* **weapon** (hold, kind, carry, mass): where it is carried, which hand(s) hold it, how much the body
  leans away from it and sinks under it;
* **weight**: one leg takes the weight: pelvis over that foot, free hip drops, free knee bends, chest
  counter-tilts, head stays level (contrapposto);
* beat modifiers (``add`` on a ``stance`` beat): ``breath`` 0..1, ``shift`` (weight towards the other
  leg, 0..1), ``look`` (head turn, degrees), ``sink`` (extra knee bend, share of leg), ``lift`` (weapon
  up, share of arm length).

Spec: ``"stance": {"weight": "l"|"r", "energy": 0..1, "free_hand": "relaxed"|"hip"}``,
``"weapon": {"carry": "hip"|"low"|"raised", "hand": "r"|"l"}`` (all optional).
"""

import math

from mathutils import Matrix, Quaternion, Vector

from . import ik
from .qmath import axis_angle

ANCHOR = {'hip': 'pelvis', 'low': 'chest', 'raised': 'chest'}


def _rot(turn=0.0, bend=0.0, tilt=0.0):
    return axis_angle((0, 0, 1), turn) @ axis_angle((1, 0, 0), bend) @ axis_angle((0, 1, 0), tilt)


class Context:
    """Per-bake facts the stance needs: weapon data (stored on the rig), build, spec settings."""

    def __init__(self, rig, spec, weapon):
        self.weapon = weapon
        st = spec.get('stance') or {}
        wsp = spec.get('weapon') or {}
        self.hand = wsp.get('hand', 'r')
        self.s_w = 1.0 if self.hand == 'l' else -1.0          # weapon side along canonical X (left +)
        self.build = float(st.get('build', weapon['build'] if weapon else 0.3))
        self.carry = wsp.get('carry', weapon['carry'] if weapon else None)
        self.hold = wsp.get('hold', weapon['hold'] if weapon else None)
        mass = weapon['mass'] if weapon else 0.0
        self.load = mass * (1.0 if self.hold == 'two' else 0.7)
        heavy = self.hold == 'two'
        default_ws = self.s_w if heavy else -self.s_w             # heavy loads sit over their own side
        w = st.get('weight')
        self.ws = {'l': 1.0, 'r': -1.0}.get(w, default_ws)
        self.energy = float(st.get('energy', 0.6 - 0.4 * self.build))
        self.free_hand = st.get('free_hand', 'hip' if self.energy > 0.55 and not heavy else 'relaxed')
        self.anchor = ANCHOR.get(self.carry, 'chest')


def _metrics(rig, M):
    L = rig.leg_len
    hips = [rig.head(M, rig.ad.legs[s][0]) for s in ('l', 'r')]
    hw = (hips[0] - hips[1]).length
    arm = rig.bone_len('upper_arm_l') + rig.bone_len('forearm_l')
    return L, hw, arm


def build(rig, ctx, base, add):
    """A new stance Pose from ``base`` (start pose) with beat modifiers ``add``."""
    add = add or {}
    breath = float(add.get('breath', 0.0))
    shift = float(add.get('shift', 0.0))
    look = float(add.get('look', 0.0))
    b, e, load = ctx.build, ctx.energy, ctx.load
    pose = base.copy()
    for role in list(pose.rot):   # stance owns every body role: start from rest rotations
        if role != 'root':
            pose.rot[role] = Quaternion()
    pose.off = Vector()
    M0 = rig.fk(pose)
    L, hw, arm = _metrics(rig, M0)
    ws = ctx.ws * (1.0 - 0.6 * min(max(shift, 0.0), 1.0))
    left, fwd, up = rig.left, rig.fwd, rig.up

    # Feet: width grows with build and load; the free foot steps forward and turns out.
    width = hw * (1.2 + 0.6 * b + 0.5 * load)
    feet = {}
    for side, sgn in (('l', 1.0), ('r', -1.0)):
        foot = rig.ad.legs[side][2]
        rest = rig.head(M0, foot)
        free = (sgn != ctx.ws)
        pos = rig.flat(rest) + up * rest.dot(up)
        pos += left * (sgn * width * 0.5 - rest.dot(left))
        pos += fwd * ((0.14 + 0.12 * e) * L if free else -0.02 * L)
        turn = sgn * (14.0 if free else 7.0)
        rot = Quaternion(up, math.radians(turn)) @ rig.world_rot(M0, foot)
        feet[side] = (pos, rot)

    # Pelvis: sink under body weight and load, shift over the weight foot, free hip drops.
    drop = L * (0.06 + 0.05 * b + 0.12 * load + 0.03 * shift + float(add.get('sink', 0.0)) - 0.012 * breath)
    over = ws * width * 0.5 * (0.45 - 0.2 * b)
    back = -0.03 * L * load if ctx.hold == 'two' else 0.0
    pose.off = up * -drop + left * over + fwd * back
    tilt_p = -ws * (4.0 + 5.0 * e)
    turn_p = -ws * 6.0 + (ctx.s_w * 8.0 if ctx.hold == 'two' else 0.0)
    pose.rot['pelvis'] = rig.sem_basis('pelvis', _rot(turn_p, 4.0 + 6.0 * b + 6.0 * load, tilt_p))

    # Spine: counter the hip tilt, hunch with build, lean away from the weapon's weight, arch back under
    # a heavy weapon held in front; breathing lifts the chest.
    lean = -ctx.s_w * 22.0 * load
    bends = {'spine': 3.0 + 5.0 * b - 6.0 * load - 1.5 * breath, 'chest': 2.0 + 5.0 * b - 4.0 * load - 3.0 * breath}
    tilts = {'spine': -tilt_p * 0.6 + lean * 0.5, 'chest': -tilt_p * 0.5 + lean * 0.5}
    turns = {'spine': -turn_p * 0.3, 'chest': -turn_p * 0.35}
    for role in ('spine', 'chest'):
        if rig.has(role):
            pose.rot[role] = rig.sem_basis(role, _rot(turns[role], bends[role], tilts[role]))
    # Head: level the eyes and look ahead.
    sum_tilt = tilt_p + tilts['spine'] + tilts['chest']
    sum_turn = turn_p + turns['spine'] + turns['chest']
    sum_bend = 4.0 + 6.0 * b + 6.0 * load + bends['spine'] + bends['chest']
    for role, share in (('neck', 0.4), ('head', 0.6)):
        if rig.has(role):
            pose.rot[role] = rig.sem_basis(role, _rot((-sum_turn * 0.85 + look) * share,
                                                      (-sum_bend * 0.75 + 2.0 * breath) * share, -sum_tilt * 0.95 * share))
    # Shoulders: the weapon side drops under load; breathing lifts both a little.
    for side, sgn in (('l', 1.0), ('r', -1.0)):
        role = 'shoulder_' + side
        if rig.has(role):
            drop_deg = (10.0 * load if sgn == ctx.s_w else 0.0) - 3.0 * breath
            pose.rot[role] = rig.sem_basis(role, axis_angle((0, 1, 0), sgn * drop_deg))

    # Legs onto the feet.
    for side, (pos, rot) in feet.items():
        ik.solve_leg(rig, pose, side, pos, rot, 1.0)

    # Weapon and hands.
    if ctx.weapon:
        carry_weapon(rig, ctx, pose, arm, L, hw, breath, float(add.get('lift', 0.0)))
    free_hand(rig, ctx, pose, arm, hw)
    return pose


def _frame(y, z):
    y = y.normalized()
    x = y.cross(z).normalized()
    return Matrix((x, y, x.cross(y))).transposed()


def carry_weapon(rig, ctx, pose, arm, L, hw, breath, lift):
    """Place the weapon for its carry style (relative to its anchor bone) and close the hands on it."""
    M = rig.fk(pose)
    left, fwd, up = rig.left, rig.fwd, rig.up
    out = left * ctx.s_w
    side = ctx.hand
    shoulder = rig.head(M, 'upper_arm_' + side)
    pelvis = rig.head(M, 'pelvis')
    load = ctx.load
    sag = up * (-0.03 * arm * load * (1.0 - breath) + lift * arm)
    if ctx.carry == 'hip':
        # Heavy two-hander rested at the hip: arms long, muzzle forward and a little down and in.
        grip = pelvis + out * (0.35 * hw + 0.08 * arm) + fwd * (0.3 * arm) + up * (0.02 * arm) + sag
        y = fwd * 0.95 - up * (0.18 + 0.2 * load) - out * 0.22
        z = up
    elif ctx.carry == 'raised':
        # Light gun held up by the shoulder, muzzle up.
        grip = shoulder - up * (0.3 * arm) + fwd * (0.42 * arm) + out * (0.32 * arm) + sag
        y = up * 0.75 + fwd * 0.6 + out * 0.15
        z = -fwd + up * 0.2
    else:
        # Blade (or anything one-handed) held low in front, point forward and down, a little out.
        grip = shoulder - up * (0.78 * arm) + fwd * (0.28 * arm) + out * (0.1 * arm) + sag
        y = fwd * 0.85 - up * 0.35 + out * 0.4
        z = up + fwd * 0.3
    w = _frame(y, z).to_4x4()
    w.translation = grip
    reach_fit(rig, ctx, M, w)
    anchor = M[rig.map[ctx.anchor]]
    rel = anchor.inverted() @ w
    pose.aux['weapon'] = (rel.translation.copy(), rel.to_quaternion())
    attach(rig, ctx, pose)


def reach_fit(rig, ctx, M, w, iterations=6):
    """Slide the weapon until every grip is within its arm's reach (keeps the elbows a little bent)."""
    hands = {'main': ctx.hand, 'off': 'l' if ctx.hand == 'r' else 'r'}
    for _ in range(iterations):
        delta, n = Vector(), 0
        for name, (point, _) in grips_world(ctx, w).items():
            side = hands[name]
            upper, fore, hand = rig.ad.arms[side]
            reach = 0.93 * (rig.bone_len(upper) + rig.bone_len(fore)) + ik.GRIP_AT * rig.bone_len(hand)
            v = rig.head(M, upper) - point
            if v.length > reach:
                delta += v.normalized() * (v.length - reach)
                n += 1
        if not n:
            return
        w.translation += delta * 0.8


def grips_world(ctx, w):
    out = {}
    for name, g in ctx.weapon['grips'].items():
        axis = Vector((0, 0, 1)) if g['wrap'] == 'up' else Vector((0, 1, 0))
        out[name] = (w @ Vector(g['point']), (w.to_3x3() @ axis).normalized())
    return out


def elbow_pole(rig, side, style):
    s = 1.0 if side == 'l' else -1.0
    if style == 'support':
        return (-rig.up * 0.9 + rig.left * s * 0.3).normalized()
    return (-rig.up * 0.5 - rig.fwd * 0.5 + rig.left * s * 0.7).normalized()


def attach(rig, ctx, pose):
    """Weapon from its anchor-relative transform; hands onto its grips. Returns the grip errors."""
    if not ctx.weapon or 'weapon' not in pose.aux or not rig.has('weapon'):
        return {}
    loc, q = pose.aux['weapon']
    M = rig.fk(pose)
    w = M[rig.map[ctx.anchor]] @ (Matrix.Translation(loc) @ q.to_matrix().to_4x4())
    mp = rig.parent_frame(M, rig.map['weapon'])
    basis = mp.inverted() @ w
    pose.rot['weapon'] = basis.to_quaternion()
    pose.loc['weapon'] = basis.translation.copy()
    errors = {}
    hands = {'main': ctx.hand, 'off': 'l' if ctx.hand == 'r' else 'r'}
    for name, (point, wrap) in grips_world(ctx, w).items():
        side = hands[name]
        style = ctx.weapon['grips'][name]['style']
        errors[name] = ik.place_hand(rig, pose, side, point, wrap, elbow_pole(rig, side, style))
    return errors


def holding(ctx):
    if not ctx.weapon:
        return set()
    sides = {ctx.hand}
    if 'off' in ctx.weapon['grips']:
        sides.add('l' if ctx.hand == 'r' else 'r')
    return sides


def free_hand(rig, ctx, pose, arm, hw):
    """The hand that is not on the weapon: hanging relaxed, or on the hip."""
    for side in ('l', 'r'):
        if side in holding(ctx):
            continue
        s = 1.0 if side == 'l' else -1.0
        upper, fore, hand = rig.ad.arms[side]
        M = rig.fk(pose)
        if ctx.free_hand == 'hip':
            target = rig.head(M, 'pelvis') + rig.left * s * (0.5 * hw + 0.1 * arm) + rig.up * (0.12 * arm) - rig.fwd * 0.02 * arm
            pole = (rig.left * s * 0.8 - rig.fwd * 0.4).normalized()
            ik.solve_two(rig, pose, (upper, fore, hand), target, pole, -rig.up * 0.6 - rig.left * s * 0.4)
        else:
            shoulder = rig.head(M, upper)
            target = shoulder - rig.up * (0.9 * arm) + rig.left * s * (0.12 * arm) + rig.fwd * (0.06 * arm)
            ik.solve_two(rig, pose, (upper, fore, hand), target, (-rig.fwd * 0.3 - rig.up * 0.2 + rig.left * s * 0.2).normalized(),
                         -rig.up + rig.fwd * 0.25)
