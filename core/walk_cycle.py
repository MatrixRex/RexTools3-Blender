"""Gait maths for the Walk Cycle Creator. No bpy here: everything is in armature space.

Conventions: the character faces -Y, +Z is up and its left side is +X (Rigify / Blender default).
Time ``t`` is the cycle phase, 0..1 for one full cycle (two steps). Each limb has a phase offset;
a limb's contact (foot strike) happens when ``t == offset``.

The key poses follow the classic contact / down / passing / up breakdown: hips are lowest just
after contact ("down") and highest just before the next one ("up"). Quadruped gaits use
Hildebrand-style footfall phase offsets.
"""

import math
from dataclasses import dataclass, field

from mathutils import Quaternion, Vector

FORWARD = Vector((0.0, -1.0, 0.0))
X_AXIS = Vector((1.0, 0.0, 0.0))
Y_AXIS = Vector((0.0, 1.0, 0.0))
Z_AXIS = Vector((0.0, 0.0, 1.0))

LIMB_ROLES = ('leg_l', 'leg_r', 'arm_l', 'arm_r')
BODY_ROLES = ('hip', 'chest', 'head')
ALL_ROLES = LIMB_ROLES + BODY_ROLES + ('weapon', 'root')

BIPED_PHASES = {'leg_l': 0.0, 'leg_r': 0.5, 'arm_l': 0.0, 'arm_r': 0.5}

# name: (duty factor, phase per limb). arm_* are the front legs.
QUAD_GAITS = {
    'WALK': (0.65, {'leg_l': 0.0, 'arm_l': 0.25, 'leg_r': 0.5, 'arm_r': 0.75}),
    'TROT': (0.5, {'leg_l': 0.0, 'arm_r': 0.0, 'leg_r': 0.5, 'arm_l': 0.5}),
    'PACE': (0.5, {'leg_l': 0.0, 'arm_l': 0.0, 'leg_r': 0.5, 'arm_r': 0.5}),
    'GALLOP': (0.4, {'leg_l': 0.0, 'leg_r': 0.1, 'arm_l': 0.5, 'arm_r': 0.6}),
}


@dataclass
class GaitSettings:
    quadruped: bool = False
    duty: float = 0.6              # fraction of the cycle a foot is planted
    phases: dict = field(default_factory=lambda: dict(BIPED_PHASES))
    stride: float = 0.5            # how far a planted foot travels back relative to the body
    step_height: float = 0.2
    foot_roll: float = 0.26        # radians, heel strike / toe off
    hip_bob: float = 0.05
    hip_sway: float = 0.05
    hip_rotation: float = 0.14     # radians, yaw toward the forward leg
    hip_tilt: float = 0.07         # radians, drop on the swing-leg side
    chest_rotation: float = 0.1    # radians, counter-rotation (biped)
    arm_fk: bool = False
    arm_swing: float = 0.2         # IK hand travel
    arm_swing_angle: float = 0.5   # FK swing, radians
    arm_delay: float = 0.05        # follow-through, fraction of the cycle
    weight: float = 0.6            # 0 floaty .. 1 heavy: impact timing, foot slap, overlap
    body_drop: float = 0.0         # lowers hips and shoulders so straight-legged rigs get bend
    tail_swing: float = 0.35       # radians, side swing at the tip (summed down the chain)
    tail_bob: float = 0.14         # radians, up/down at the tip
    tail_delay: float = 0.2        # fraction of the cycle from base to tip
    wing_bounce: float = 0.17      # radians, folded wings lifting after the body drops
    wing_delay: float = 0.12       # fraction of the cycle from root to tip
    root_motion: bool = False
    lean: float = 0.0              # radians, forward pitch of the upper body (running)
    arm_hold: dict = field(default_factory=dict)   # role: share of the arm swing kept (held weapon)
    weapon_sway: float = 0.12      # radians, follow-through of a carried weapon
    weapon_delay: float = 0.1      # fraction of the cycle from base to tip
    foot_shift: dict = field(default_factory=dict)  # role: sideways (X) offset of the planted line


@dataclass
class Pose:
    """Absolute armature-space offset from rest. ``None`` means "do not key this channel"."""
    loc: Vector = None
    rot: Quaternion = None


def travel_per_cycle(s):
    """Distance the body covers in one full cycle at the given stride and duty factor."""
    return s.stride / max(s.duty, 0.05)


def root_offset(s, t):
    if not s.root_motion:
        return Vector()
    return FORWARD * (travel_per_cycle(s) * t)


def _smooth(u):
    return u * u * (3.0 - 2.0 * u)


def _cruise(u, a=0.25):
    """0..1 with zero speed at both ends: accelerate, cruise, decelerate (peak 1.33x average).

    Lower peak speed than smoothstep (1.5x), so the swinging foot doesn't dart forward."""
    v = 1.0 / (1.0 - a)
    if u < a:
        return v * u * u / (2.0 * a)
    if u > 1.0 - a:
        return 1.0 - v * (1.0 - u) ** 2 / (2.0 * a)
    return v * (u - a / 2.0)


def _ease(x):
    return (1.0 - math.cos(math.pi * x)) / 2.0


def _foot_marks(s):
    """Stance fractions where the foot is flat after heel strike and where the heel lifts."""
    w = s.weight
    return 0.3 - 0.2 * w, 0.55 + 0.15 * w


def _leg(s, role, t):
    duty = s.duty
    p = (t - s.phases[role]) % 1.0
    e = s.stride
    r = s.foot_roll
    flat, heel_off = _foot_marks(s)
    if p < duty:
        u = p / duty
        y = -e / 2.0 + e * u           # planted: slides back under the body at constant speed
        z = 0.0
        if u < flat:                   # heel strike, then the foot slaps flat
            roll = -r * (1.0 - u / flat)
        elif u < heel_off:
            roll = 0.0
        else:                          # heel lifts, rolling onto the toe
            roll = r * (u - heel_off) / (1.0 - heel_off)
    else:
        u = (p - duty) / (1.0 - duty)
        # Ease in world space, so the foot leaves and lands with no ground speed instead of
        # sliding into contact; relative to the body that means matching the stance speed.
        d = travel_per_cycle(s)
        y = e / 2.0 - d * _cruise(u) + d * (1.0 - duty) * u
        z = s.step_height * math.sin(math.pi * (u ** (0.85 - 0.2 * s.weight)))   # peak a bit early
        roll = r * math.cos(math.pi * u)
    # Positive rotation about +X turns the toe down (forward is -Y).
    return Vector((s.foot_shift.get(role, 0.0), y, z)), Quaternion(X_AXIS, roll)


def _leg_key_phases(s):
    """(local phase, linear) per key. linear: True = all location axes, 'Z' = height only."""
    d = s.duty
    flat, heel_off = _foot_marks(s)
    stance = [(0.0, True), (d * flat, True), (d * heel_off, True)]   # constant ground speed
    swing = [(d, False)] + [(d + (1.0 - d) * k, False) for k in (0.2, 0.4, 0.6)]
    swing.append((d + (1.0 - d) * 0.8, 'Z'))   # straight down into contact: lands with speed
    return stance + swing


def _two_bobs(s, a, b):
    """True when two limbs are about half a cycle apart, so the body bobs twice per cycle."""
    return abs(((s.phases[b] - s.phases[a]) % 1.0) - 0.5) < 0.15


def run_blend(s):
    """0 for a walk, 1 for a run: the body is airborne once the duty factor drops below 0.5."""
    if s.quadruped:
        return 0.0
    return min(1.0, max(0.0, (0.55 - s.duty) / 0.25))


def _bob_shape(s):
    """Down and up positions within one bob (0 = contact). Heavier = quicker drop into down.

    A run is lowest at mid-stance and highest in the middle of the flight phase."""
    down, up = 0.25 - 0.15 * s.weight, 0.75
    k = run_blend(s)
    return down + (s.duty - down) * k, up + (s.duty + 0.5 - up) * k


def _bob(s, u):
    """-1 at down, +1 at up; ``u`` is the phase within one bob."""
    down, up = _bob_shape(s)
    u %= 1.0
    if down <= u < up:
        return -1.0 + 2.0 * _ease((u - down) / (up - down))
    span = 1.0 - (up - down)
    return 1.0 - 2.0 * _ease(((u - up) % 1.0) / span)


def _bob_layout(s, ref, pair):
    """(phase of the first contact, bobs per cycle) for the body part carried by ref/pair."""
    return s.phases[ref], (2 if _two_bobs(s, ref, pair) else 1)


def _body_motion(s, t, ref, pair, rot_amp, counter=False, lean=0.0):
    """Bob, sway, surge and rotation of the body part carried by the limbs ``ref``/``pair``."""
    start, count = _bob_layout(s, ref, pair)
    tp = t - start
    bob = _bob(s, tp * count)
    z = s.hip_bob * bob - s.body_drop
    # Braking at contact, push-off later: the body drifts back a little as it drops.
    y = -s.hip_bob * 0.4 * s.weight * bob
    x = s.hip_sway * math.sin(2.0 * math.pi * tp)    # shift over the planted leg
    sign = -1.0 if counter else 1.0
    yaw = sign * -rot_amp * math.cos(2.0 * math.pi * tp)   # forward leg's side goes forward
    tilt_amp = s.hip_tilt * (0.5 if counter else 1.0)
    tilt = sign * -tilt_amp * math.sin(2.0 * math.pi * tp)  # swing side drops
    rot = Quaternion(X_AXIS, lean) @ Quaternion(Z_AXIS, yaw) @ Quaternion(Y_AXIS, tilt)
    return Vector((x, y, z)), rot


def _lag(s, role):
    """Overlap: the upper body settles a beat after the hips."""
    lags = {'head': 0.03} if s.quadruped else {'chest': 0.03, 'head': 0.06}
    return lags.get(role, 0.0) * s.weight


def _hip(s, t):
    return _body_motion(s, t, 'leg_l', 'leg_r', s.hip_rotation, lean=s.lean * 0.6)


def _chest(s, t):
    if s.quadruped:
        return _body_motion(s, t, 'arm_l', 'arm_r', s.chest_rotation)
    loc, _ = _hip(s, t - _lag(s, 'chest'))
    # Total lean in armature space; the chest bone only adds what the hips don't already carry.
    _, rot = _body_motion(s, t, 'leg_l', 'leg_r', s.chest_rotation, counter=True, lean=s.lean)
    return loc, rot


def _body_key_times(s, role):
    if s.quadruped and role in ('chest', 'head'):
        ref, pair = 'arm_l', 'arm_r'
    else:
        ref, pair = 'leg_l', 'leg_r'
    start, count = _bob_layout(s, ref, pair)
    down, up = _bob_shape(s)
    marks = [0.0, down, (down + up) / 2.0, up, (up + 1.0 + down) / 2.0]
    lag = _lag(s, role)
    times = []
    for k in range(count):
        for m in marks:
            times.append(((start + lag + (k + m) / count) % 1.0, False))
    if count == 1:   # keep the once-per-cycle sway and turn round
        times += [((start + lag + q / 4.0) % 1.0, False) for q in (0.5, 1.5, 2.5, 3.5)]
    if role == 'head':
        # The head cancels the chest's turn, so it also needs keys where the chest has them.
        times += _body_key_times(s, 'chest')
    return times


def _arm_forward(s, role, t):
    """-1 (back) .. +1 (forward). Biped arms swing opposite their own side's leg."""
    leg = 'leg_l' if role == 'arm_l' else 'leg_r'
    return -math.cos(2.0 * math.pi * (t - s.phases[leg] - s.arm_delay))


def swing_axis(arm_dir):
    """Rotation axis that swings a bone pointing along ``arm_dir`` toward the front."""
    axis = arm_dir.cross(FORWARD)
    if axis.length < 1e-4:
        return Vector((-1.0, 0.0, 0.0))
    return axis.normalized()


def evaluate(s, role, t, arm_dir=None):
    """Absolute armature-space pose of ``role`` at unwrapped cycle time ``t``."""
    root = root_offset(s, t)
    if role == 'root':
        return Pose(loc=root, rot=None)
    if role in ('leg_l', 'leg_r') or (s.quadruped and role in ('arm_l', 'arm_r')):
        loc, rot = _leg(s, role, t)
        return Pose(loc=loc + root, rot=rot)
    if role == 'hip':
        loc, rot = _hip(s, t)
        return Pose(loc=loc + root, rot=rot)
    if role == 'chest':
        loc, rot = _chest(s, t)
        return Pose(loc=loc + root, rot=rot)
    if role == 'head':
        loc, _ = _chest(s, t - _lag(s, 'head') + _lag(s, 'chest'))
        # Cancels what it inherits, so it stays level, except for half the lean: runners look ahead, not at the ground.
        return Pose(loc=loc + root, rot=Quaternion(X_AXIS, s.lean * 0.5))
    if role == 'weapon':   # a weapon the hands are attached to rides the body
        loc, _ = _chest(s, t)
        return Pose(loc=loc + root, rot=None)
    if role in ('arm_l', 'arm_r'):
        f = _arm_forward(s, role, t) * s.arm_hold.get(role, 1.0)
        _, chest_rot = _chest(s, t)
        if s.arm_fk:
            swing = Quaternion(swing_axis(arm_dir or Vector((0, 0, -1))), f * s.arm_swing_angle / 2.0)
            return Pose(loc=None, rot=chest_rot @ swing)
        chest_loc, _ = _chest(s, t)
        a = s.arm_swing / 2.0
        hand = Vector((0.0, -f * a, 0.3 * a * f * f))     # small lift at both ends of the arc
        return Pose(loc=hand + chest_loc + root, rot=None)
    raise ValueError(role)


def key_times(s, role):
    """Sorted ``(t, linear)`` keys in 0..1 for ``role``; the caller repeats the first at t+1."""
    if role == 'root':
        return [(0.0, True)]
    if role == 'weapon':
        return _body_key_times(s, 'chest')
    if role in ('leg_l', 'leg_r') or (s.quadruped and role in ('arm_l', 'arm_r')):
        off = s.phases[role]
        keys = [((p + off) % 1.0, lin) for p, lin in _leg_key_phases(s)]
    elif role in ('arm_l', 'arm_r'):
        leg = 'leg_l' if role == 'arm_l' else 'leg_r'
        off = s.phases[leg] + s.arm_delay
        keys = [((off + k / 4.0) % 1.0, False) for k in range(4)]
    else:
        keys = _body_key_times(s, role)
    return sorted(keys)
