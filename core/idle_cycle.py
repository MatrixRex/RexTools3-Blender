"""Idle cycle math: layered, looping breathing and subtle body motion. No bpy here.

Every layer is a wave that repeats a whole number of times per loop, so the cycle always closes
seamlessly. Layers with different counts (and a second, faster harmonic) drift in and out of step,
which is what keeps a short loop from looking mechanical. Rotations are in armature axes (the
character faces -Y, left is +X); poses are absolute, the rig converts them per bone.
"""

import math
from dataclasses import dataclass

from mathutils import Quaternion, Vector

from . import walk_cycle as wc
from . import walk_cycle_appendages as wca

TAU = 2.0 * math.pi
INHALE = 0.4            # share of a breath spent breathing in; the out-breath is slower to finish
KEYS_PER_WAVE = 10      # keys per repeat of the fastest layer


@dataclass
class IdleSettings:
    """A layer with a zero amount is off."""
    arm_fk: bool = True
    breath: float = 0.0         # radians, chest pitch across the breath
    bob: float = 0.0            # vertical hip dip and rise with each breath
    breath_count: int = 2       # breaths per loop
    shift: float = 0.0          # sideways hip travel when the weight moves
    shift_tilt: float = 0.0     # radians, hips rise on the loaded side
    shift_count: int = 1
    drift: float = 0.0          # radians, slow turn of hips and chest
    drift_count: int = 1
    head_look: float = 0.0      # radians, head glances
    head_count: int = 1
    arm_angle: float = 0.0      # radians, FK arm flare and follow-through
    arm_reach: float = 0.0      # IK hand flare and follow-through
    relax_arms: float = 0.0     # 0..1 posture blend lowering T-pose/A-pose FK arms toward the sides
    overlap: float = 0.6        # 0 all parts move together .. 1 each part settles later than the last
    tail_sway: float = 0.0      # radians, tip swing
    weapon_mode: str = 'NONE'   # 'NONE', 'ONE_HAND_R', 'ONE_HAND_L', 'TWO_HAND_R', 'TWO_HAND_L', 'WEAPON_BONE'
    weapon_hold: float = 0.35   # share of arm motion kept on the weapon-holding arm
    weapon_sway: float = 0.0    # radians, carried weapon sway
    rotation_only: bool = True  # key rotation only on chest and head (keeps hip translation)
    plant_drop: float = 0.0     # hips sit this much lower so planted legs can reach (set by the rig)
    root_motion: bool = False   # read by WalkRig; an idle never travels


def motion_scale(motion):
    """Map the 0..1 Motion slider to an amplitude multiplier: 0.25 subtle, 1.0 stylized, 1.8 exaggerated."""
    m = min(max(float(motion), 0.0), 1.0)
    if m <= 0.5:
        return 0.25 + 0.75 * (m / 0.5)
    return 1.0 + 0.8 * ((m - 0.5) / 0.5)


def describe_motion(motion):
    """Short label for the Motion slider."""
    if motion < 0.2:
        return "Subtle"
    if motion < 0.45:
        return "Natural"
    if motion < 0.75:
        return "Stylized"
    return "Exaggerated"


def breath_wave(u):
    """0..1 breath at ``u`` breaths in: a quicker rise, then a longer release."""
    u %= 1.0
    if u < INHALE:
        return 0.5 - 0.5 * math.cos(math.pi * u / INHALE)
    return 0.5 + 0.5 * math.cos(math.pi * (u - INHALE) / (1.0 - INHALE))


def wobble(count, t, phase=0.0):
    """-1..1 wave: ``count`` repeats per loop plus a weaker faster harmonic so it never feels like a sine."""
    a = math.sin(TAU * (count * t + phase))
    b = math.sin(TAU * ((count + 1) * t + phase * 2.7 + 0.31))
    return (a + 0.5 * b) / 1.5


def _lag(s, role):
    lags = {
        'chest': 0.06,
        'head': 0.11,
        'arm_l': 0.13,
        'forearm_l': 0.21,
        'hand_l': 0.29,
        'arm_r': 0.19,
        'forearm_r': 0.27,
        'hand_r': 0.35,
    }
    return lags.get(role, 0.0) * s.overlap


def _hip(s, t):
    sh = math.sin(TAU * s.shift_count * t)
    sink = 1.0 - breath_wave(s.breath_count * t)
    z = -s.bob * sink - 0.2 * s.shift * sh * sh - s.plant_drop
    y = -0.2 * s.bob * sink
    loc = Vector((s.shift * sh, y, z))
    rot = (Quaternion(wc.Y_AXIS, -s.shift_tilt * sh)
           @ Quaternion(wc.Z_AXIS, 0.45 * s.drift * wobble(s.drift_count, t, 0.2)))
    return loc, rot


def chest_breath_lift(s, t):
    """Subtle upward chest expansion on breath when ``rotation_only`` is off."""
    if s.rotation_only or s.bob <= 0.0:
        return Vector()
    tl = t - _lag(s, 'chest')
    lift = 0.3 * s.bob * breath_wave(s.breath_count * tl)
    return Vector((0.0, 0.0, lift))


def _chest(s, t):
    tl = t - _lag(s, 'chest')
    _, hip_rot = _hip(s, tl)
    sh = math.sin(TAU * s.shift_count * tl)
    bw = breath_wave(s.breath_count * tl) - 0.2
    own = (Quaternion(wc.X_AXIS, -s.breath * bw)
           @ Quaternion(wc.Y_AXIS, 0.9 * s.shift_tilt * sh)
           @ Quaternion(wc.Z_AXIS, s.drift * wobble(s.drift_count, tl)))
    return None, hip_rot @ own


def _head(s, t):
    tl = t - _lag(s, 'head')
    _, chest_rot = _chest(s, t)
    carry = Quaternion().slerp(chest_rot, 0.45)
    bw = breath_wave(s.breath_count * tl) - 0.2
    # Partially stabilized: follows some torso rotation while adding a breath nod, glances and slight tilt.
    own = (Quaternion(wc.X_AXIS, -0.35 * s.breath * bw)
           @ Quaternion(wc.Z_AXIS, s.head_look * wobble(s.head_count, tl, 0.45))
           @ Quaternion(wc.X_AXIS, 0.4 * s.head_look * wobble(s.head_count, tl, 0.8))
           @ Quaternion(wc.Y_AXIS, 0.25 * s.head_look * wobble(s.head_count, tl, 0.15)))
    return None, carry @ own


def _flare_axis(arm_dir, swing_ax):
    """Rotation axis that flares ``arm_dir`` outward (+X on the left side)."""
    axis = swing_ax.cross(arm_dir)
    if axis.length < 1e-4:
        return wc.FORWARD.copy()
    return axis.normalized()


def arm_relax_rotation(arm_dir, side, relax):
    """Armature-space rotation lowering a T-pose/A-pose FK arm toward a relaxed stance by the sides."""
    if relax <= 0.0:
        return Quaternion()
    d = (arm_dir or Vector((side, 0.0, 0.0))).normalized()
    target = Vector((side * 0.22, 0.0, -0.975)).normalized()
    if d.z <= target.z + 1e-4:
        return Quaternion()
    return Quaternion().slerp(d.rotation_difference(target), min(max(relax, 0.0), 1.0))


def _holding_arm(s, role):
    """True if ``role`` (or its side) is holding a weapon under ``s.weapon_mode``."""
    m = s.weapon_mode
    if m == 'NONE':
        return False
    if m == 'WEAPON_BONE':
        return True
    if m in ('ONE_HAND_R', 'TWO_HAND_R'):
        return role.endswith('_r')
    if m in ('ONE_HAND_L', 'TWO_HAND_L'):
        return role.endswith('_l')
    return False


def _arm(s, role, t, arm_dir):
    holding = _holding_arm(s, role)
    ik_two = not s.arm_fk and s.weapon_mode in ('TWO_HAND_R', 'TWO_HAND_L')
    lag_role = ('arm_r' if s.weapon_mode == 'TWO_HAND_R' else 'arm_l') if ik_two else role
    tl = t - _lag(s, lag_role)
    _, chest_rot = _chest(s, tl)
    side = (-1.0 if s.weapon_mode == 'TWO_HAND_R' else 1.0) if ik_two else (1.0 if role == 'arm_l' else -1.0)
    sh = math.sin(TAU * s.shift_count * tl)
    bw01 = breath_wave(s.breath_count * tl)
    bw = bw01 - 0.25
    scale = s.weapon_hold if (holding or ik_two) else 1.0
    if s.arm_fk:
        d = (arm_dir or Vector((0.0, 0.0, -1.0))).normalized()
        relax = 0.0 if holding else s.relax_arms
        relax_q = arm_relax_rotation(d, side, relax)
        d_eff = (relax_q @ d).normalized()
        s_ax = wc.swing_axis(d_eff)
        f_ax = _flare_axis(d_eff, s_ax)
        ang = s.arm_angle * scale
        swing = Quaternion(s_ax, ang * (-0.35 * bw + 0.7 * side * sh))
        # Subtle outward clearance only so shoulders stay relaxed instead of flapping like wings.
        flare = Quaternion(f_ax, side * ang * (0.16 * bw01 + 0.06 * abs(sh)))
        return wc.Pose(loc=None, rot=chest_rot @ flare @ swing @ relax_q)
    hip_loc, _ = _hip(s, tl)
    reach = s.arm_reach * scale
    hand = Vector((
        side * 0.18 * reach * bw01,
        -0.85 * reach * (0.4 * bw + 0.6 * side * sh),
        reach * (bw + 0.25 * side * sh),
    ))
    return wc.Pose(loc=hip_loc + hand, rot=None)


def arm_chain_delta(s, role, t, bone_dir=None):
    """Follow-through rotation for an FK forearm or hand trailing its upper arm."""
    holding = _holding_arm(s, role)
    tl = t - _lag(s, role)
    side = 1.0 if role.endswith('_l') else -1.0
    sh = math.sin(TAU * s.shift_count * tl)
    bw01 = breath_wave(s.breath_count * tl)
    bw = bw01 - 0.25
    d = (bone_dir or Vector((0.0, 0.0, -1.0))).normalized()
    s_ax = wc.swing_axis(d)
    ang = s.arm_angle * (s.weapon_hold if holding else 1.0)
    if role.startswith('forearm_'):
        # Keep elbow bend >= 0 so straight rest arms flex naturally without hyperextending backward.
        bend = 0.4 * (1.0 - bw01) + 0.45 * (1.0 + side * sh)
        relax_bend = 0.0 if holding else 0.22 * s.relax_arms
        return Quaternion(s_ax, ang * 0.85 * bend + relax_bend)
    f_ax = _flare_axis(d, s_ax)
    return (Quaternion(s_ax, ang * 0.9 * (-0.6 * bw + 0.7 * side * sh))
            @ Quaternion(f_ax, side * ang * 0.35 * (bw - 0.3 * side * sh)))


def evaluate(s, role, t, arm_dir=None):
    """Absolute armature-space pose of ``role`` at unwrapped cycle time ``t``."""
    if role == 'hip':
        loc, rot = _hip(s, t)
    elif role == 'chest':
        loc, rot = _chest(s, t)
    elif role == 'head':
        loc, rot = _head(s, t)
    elif role in ('arm_l', 'arm_r'):
        return _arm(s, role, t, arm_dir)
    else:
        raise ValueError(role)
    return wc.Pose(loc=loc, rot=rot)


def tail_rotation(s, i, n, t):
    """Relative rotation of tail segment ``i`` of ``n``: sways with the weight shift, lifts with the breath."""
    w = wca._weights(n)[i]
    tl = t - s.overlap * 0.3 * (i + 1) / n
    side = s.tail_sway * w * wobble(s.shift_count, tl, 0.6)
    lift = 0.3 * s.tail_sway * w * wobble(s.breath_count, tl, 0.1)
    return Quaternion(wc.Z_AXIS, side) @ Quaternion(wc.X_AXIS, lift)


def sample_times(s, length):
    """Evenly spaced ``(t, linear)`` keys, dense enough for the fastest layer."""
    top = max(s.breath_count, s.shift_count, s.drift_count + 1, s.head_count + 1, 1)
    n = min(length, max(8, KEYS_PER_WAVE * top))
    return [(k / n, False) for k in range(n)]


IDLE_PRESETS = {
    'STYLIZED': {
        'cycle_length': 96,
        'motion': 0.3,
        'overlap': 0.54,
        'use_breath': True,
        'breath_amount': 0.3157,
        'bob_amount': 0.01,
        'breath_count': 2,
        'use_shift': True,
        'shift_amount': 0.01,
        'shift_tilt': 0.01745,
        'shift_count': 2,
        'use_drift': True,
        'drift_amount': 0.0,
        'drift_count': 1,
        'use_head': True,
        'head_amount': 0.1222,
        'head_count': 1,
        'use_arms': True,
        'arm_angle': 0.05236,
        'arm_reach': 0.04,
    },
    'SUBTLE': {
        'cycle_length': 120,
        'motion': 0.15,
        'overlap': 0.65,
        'use_breath': True,
        'breath_amount': 0.0873,
        'bob_amount': 0.008,
        'breath_count': 2,
        'use_shift': True,
        'shift_amount': 0.012,
        'shift_tilt': 0.01745,
        'shift_count': 1,
        'use_drift': True,
        'drift_amount': 0.0262,
        'drift_count': 1,
        'use_head': True,
        'head_amount': 0.0873,
        'head_count': 1,
        'use_arms': True,
        'arm_angle': 0.0524,
        'arm_reach': 0.02,
    },
    'NATURAL': {
        'cycle_length': 96,
        'motion': 0.4,
        'overlap': 0.6,
        'use_breath': True,
        'breath_amount': 0.1047,
        'bob_amount': 0.02,
        'breath_count': 2,
        'use_shift': True,
        'shift_amount': 0.02,
        'shift_tilt': 0.0349,
        'shift_count': 1,
        'use_drift': True,
        'drift_amount': 0.0436,
        'drift_count': 1,
        'use_head': True,
        'head_amount': 0.1222,
        'head_count': 2,
        'use_arms': True,
        'arm_angle': 0.1047,
        'arm_reach': 0.035,
    },
    'ALERT': {
        'cycle_length': 64,
        'motion': 0.65,
        'overlap': 0.45,
        'use_breath': True,
        'breath_amount': 0.1571,
        'bob_amount': 0.035,
        'breath_count': 2,
        'use_shift': True,
        'shift_amount': 0.025,
        'shift_tilt': 0.0349,
        'shift_count': 2,
        'use_drift': True,
        'drift_amount': 0.0349,
        'drift_count': 1,
        'use_head': True,
        'head_amount': 0.1745,
        'head_count': 2,
        'use_arms': True,
        'arm_angle': 0.1396,
        'arm_reach': 0.05,
    },
}
