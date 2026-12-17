"""Keeps the feet planted while the idle moves the hips. No bpy here.

An IK leg needs nothing: its foot control does not follow the hips. An FK leg (thigh, shin, foot)
follows the hips, so each frame a two-bone solve bends the leg to hold the ankle exactly where the
character was posed, and the foot keeps its pose orientation. Everything is measured from the pose
the legs are held in (``pose_bone.head``), so Hold Pose and planting work together.
"""

import math

from mathutils import Quaternion, Vector

FORWARD = Vector((0.0, -1.0, 0.0))   # armature axes: the character faces -Y
REACH_MARGIN = 0.998                 # the straightest the leg is asked to get


class ReachGuard:
    """Tracks a planted ankle against a hip-driven thigh joint in armature space."""

    def __init__(self, thigh, ankle, pivot, under_hip, reach):
        self.a, self.f = Vector(thigh), Vector(ankle)
        self.pivot = Vector(pivot)         # held head of the hip bone the leg turns with
        self.under_hip = under_hip
        self.reach = reach

    def _thigh_head(self, d, r):
        if not self.under_hip:
            return self.a.copy()
        return self.pivot + d + r @ (self.a - self.pivot)

    def ankle_distance(self, d, r):
        """How far the thigh head now is from the held ankle: more than ``reach`` means it can't stay planted."""
        return (self.f - self._thigh_head(d, r)).length


class LegPlant(ReachGuard):
    """One FK leg in its held pose. All positions are armature space."""

    def __init__(self, thigh, knee, ankle, pivot, under_hip):
        k = Vector(knee)
        l1 = (k - Vector(thigh)).length
        l2 = (Vector(ankle) - k).length
        super().__init__(thigh, ankle, pivot, under_hip, l1 + l2)
        self.k = k
        self.l1 = l1
        self.l2 = l2
        axis = (self.f - self.a)
        bend = (self.k - self.a)
        if axis.length > 1e-9:
            axis.normalize()
            bend = bend - axis * bend.dot(axis)
        if bend.length > 0.02 * self.reach and bend.normalized().dot(FORWARD) > 0.5:
            self.pole = bend.normalized()
        else:
            self.pole = FORWARD.copy()   # straight or sideways-offset rest leg: bend knee forward

    def solve(self, d, r):
        """Absolute rotations (thigh, shin, foot) that keep the ankle planted for hip motion ``(d, r)``."""
        if not self.under_hip:
            return Quaternion(), Quaternion(), Quaternion()
        a2 = self._thigh_head(d, r)
        to_f = self.f - a2
        dist = min(max(to_f.length, abs(self.l1 - self.l2) + 1e-4), self.reach * REACH_MARGIN)
        u = to_f.normalized() if to_f.length > 1e-9 else (self.f - self.a).normalized()
        pole = r @ self.pole
        pole = pole - u * pole.dot(u)
        pole = pole.normalized() if pole.length > 1e-6 else (FORWARD - u * FORWARD.dot(u)).normalized()
        a = (self.l1 ** 2 - self.l2 ** 2 + dist ** 2) / (2.0 * dist)
        h = math.sqrt(max(self.l1 ** 2 - a ** 2, 0.0))
        k2 = a2 + u * a + pole * h
        f2 = a2 + u * dist
        q_thigh = (self.k - self.a).rotation_difference(k2 - a2)
        q_shin = (self.f - self.k).rotation_difference(f2 - k2)
        return q_thigh, q_shin, Quaternion()   # the foot keeps its held orientation
