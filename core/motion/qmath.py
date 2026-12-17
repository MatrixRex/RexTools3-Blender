"""Quaternion helpers: log/exp maps so poses can be blended, extrapolated and offset linearly."""

import math

from mathutils import Quaternion, Vector


def qlog(q):
    """Rotation vector (axis * angle, shortest way round) of a unit quaternion."""
    q = q.normalized()
    if q.w < 0.0:
        q = -q
    s = math.sqrt(q.x * q.x + q.y * q.y + q.z * q.z)
    if s < 1e-9:
        return Vector((0.0, 0.0, 0.0))
    angle = 2.0 * math.atan2(s, q.w)
    return Vector((q.x, q.y, q.z)) * (angle / s)


def qexp(v):
    angle = v.length
    if angle < 1e-9:
        return Quaternion()
    return Quaternion(v / angle, angle)


def blend(a, b, t):
    """Slerp that also extrapolates (t outside [0, 1])."""
    return a @ qexp(qlog(a.inverted() @ b) * t)


def axis_angle(axis, degrees):
    return Quaternion(Vector(axis), math.radians(degrees))
