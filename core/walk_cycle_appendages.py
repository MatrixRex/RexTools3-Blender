"""Tail and wing overlap for the Walk Cycle Creator. No bpy here.

Both are FK chains driven by the body: each segment gets a small rotation relative to its parent,
delayed a little more down the chain, so the motion travels from the base to the tip. Rotations
are in armature axes (character faces -Y, left is +X); the caller converts them per bone.
"""

import math

from mathutils import Quaternion

from . import walk_cycle as wc

CHAIN_KEYS = 8


def _weights(n):
    """Share of the total angle per segment, growing toward the tip (sums to 1)."""
    total = n * (n + 1) / 2.0
    return [(i + 1) / total for i in range(n)]


def _lag(delay, i, n):
    return delay * (i + 1) / n


def _body_bob(s, t, ref, pair):
    start, count = wc._bob_layout(s, ref, pair)
    return wc._bob(s, (t - start) * count), start


def tail_rotation(s, i, n, t):
    """Relative rotation of tail segment ``i`` of ``n`` at cycle time ``t``."""
    w = _weights(n)[i]
    t_lag = t - _lag(s.tail_delay, i, n)
    _, start = _body_bob(s, t_lag, 'leg_l', 'leg_r')
    # Hips yaw toward the forward leg; the tail's inertia swings it the other way.
    side = s.tail_swing * w * math.cos(2.0 * math.pi * (t_lag - start))
    bob, _ = _body_bob(s, t_lag, 'leg_l', 'leg_r')
    lift = -s.tail_bob * w * bob   # body drops, the tail tip lags up (+X rotation lifts a +Y tail)
    return Quaternion(wc.Z_AXIS, side) @ Quaternion(wc.X_AXIS, lift)


def wing_rotation(s, side_sign, i, n, t):
    """Relative rotation of wing segment ``i`` of ``n``; ``side_sign`` is +1 left, -1 right."""
    w = _weights(n)[i]
    t_lag = t - _lag(s.wing_delay, i, n)
    ref, pair = ('arm_l', 'arm_r') if s.quadruped else ('leg_l', 'leg_r')
    bob, _ = _body_bob(s, t_lag, ref, pair)
    raise_angle = -s.wing_bounce * w * bob   # body drops, wings lag up
    # Rotating about +Y lowers a wing that points to +X, so the left wing lifts with -Y.
    return Quaternion(wc.Y_AXIS, -side_sign * raise_angle)


def weapon_rotation(s, i, n, t):
    """Follow-through of a carried weapon: its tip lags the body bob and swings against the turn."""
    w = _weights(n)[i]
    t_lag = t - _lag(s.weapon_delay, i, n)
    bob, start = _body_bob(s, t_lag, 'leg_l', 'leg_r')
    side = 0.5 * s.weapon_sway * w * math.cos(2.0 * math.pi * (t_lag - start))
    lift = -s.weapon_sway * w * bob
    return Quaternion(wc.Z_AXIS, side) @ Quaternion(wc.X_AXIS, lift)


def chain_key_times(delay, i, n):
    lag = _lag(delay, i, n)
    return sorted(((k / CHAIN_KEYS + lag) % 1.0, False) for k in range(CHAIN_KEYS))
