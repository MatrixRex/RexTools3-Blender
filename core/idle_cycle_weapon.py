"""Weapon holding and two-handed arm sync for Idle Cycle Creator. No bpy here."""

import math

from mathutils import Quaternion, Vector

from . import idle_cycle as ic
from . import walk_cycle as wc
from . import walk_cycle_appendages as wca

REACH_MARGIN = 0.998


def weapon_sway_rotation(s, t):
    """Subtle breathing lift and side sway for a carried weapon bone."""
    tl = t - 0.14 * s.overlap
    bw = ic.breath_wave(s.breath_count * tl) - 0.25
    sh = math.sin(ic.TAU * s.shift_count * tl)
    return Quaternion(wc.Z_AXIS, 0.5 * s.weapon_sway * sh) @ Quaternion(wc.X_AXIS, -s.weapon_sway * bw)


def weapon_chain_rotation(s, i, n, t):
    """Tip-weighted follow-through rotation for a weapon bone chain."""
    w = wca._weights(n)[i]
    tl = t - s.overlap * 0.2 * (i + 1) / n
    bw = ic.breath_wave(s.breath_count * tl) - 0.25
    sh = math.sin(ic.TAU * s.shift_count * tl)
    return Quaternion(wc.Z_AXIS, 0.5 * s.weapon_sway * w * sh) @ Quaternion(wc.X_AXIS, -s.weapon_sway * w * bw)


class ArmFollowSolver:
    """Two-bone FK sync keeping the off-hand locked relative to the main hand in held pose."""

    def __init__(self, pivot, m_arm, m_elbow, m_wrist, f_arm, f_elbow, f_wrist, fol_side, under_pivot):
        self.pivot = Vector(pivot)
        self.m_arm = Vector(m_arm)
        self.m_elbow = Vector(m_elbow)
        self.m_wrist = Vector(m_wrist)
        self.f_arm = Vector(f_arm)
        self.f_elbow = Vector(f_elbow)
        self.f_wrist = Vector(f_wrist)
        self.fol_side = fol_side
        self.under_pivot = under_pivot

        self.l1 = (self.f_elbow - self.f_arm).length
        self.l2 = (self.f_wrist - self.f_elbow).length
        self.reach = self.l1 + self.l2

        axis = self.f_wrist - self.f_arm
        bend = self.f_elbow - self.f_arm
        if axis.length > 1e-9:
            axis_n = axis.normalized()
            bend = bend - axis_n * bend.dot(axis_n)
        if bend.length > 0.02 * self.reach:
            self.pole = bend.normalized()
        else:
            self.pole = Vector((fol_side * 0.5, 0.85, -0.2)).normalized()

    def solve(self, d_piv, r_piv, r_m_arm, r_m_fore, r_m_hand):
        """Return armature-space ``(q_arm, q_forearm, q_hand)`` for the follower arm."""
        m_arm_t = self.pivot + d_piv + r_piv @ (self.m_arm - self.pivot)
        m_elbow_t = m_arm_t + r_m_arm @ (self.m_elbow - self.m_arm)
        m_wrist_t = m_elbow_t + r_m_fore @ (self.m_wrist - self.m_elbow)

        target = m_wrist_t + r_m_hand @ (self.f_wrist - self.m_wrist)
        f_arm_t = (self.pivot + d_piv + r_piv @ (self.f_arm - self.pivot)) if self.under_pivot else self.f_arm.copy()

        to_t = target - f_arm_t
        dist = min(max(to_t.length, abs(self.l1 - self.l2) + 1e-4), self.reach * REACH_MARGIN)
        u = to_t.normalized() if to_t.length > 1e-9 else (self.f_wrist - self.f_arm).normalized()

        pole = r_piv @ self.pole
        pole = pole - u * pole.dot(u)
        if pole.length > 1e-6:
            pole.normalize()
        else:
            fallback = Vector((self.fol_side * 0.5, 0.85, -0.2))
            pole = (fallback - u * fallback.dot(u)).normalized()

        a = (self.l1 ** 2 - self.l2 ** 2 + dist ** 2) / (2.0 * dist)
        h = math.sqrt(max(self.l1 ** 2 - a ** 2, 0.0))
        k2 = f_arm_t + u * a + pole * h
        f2 = f_arm_t + u * dist

        q_arm = (self.f_elbow - self.f_arm).rotation_difference(k2 - f_arm_t)
        q_fore = (self.f_wrist - self.f_elbow).rotation_difference(f2 - k2)
        return q_arm, q_fore, r_m_hand
