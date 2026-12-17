"""Pose matching for shared deform/FK chains and two-bone IK targets."""

import math
from mathutils import Matrix, Vector

from .humanoid_map import blend_key

STRAIGHT_BULGE = 0.045      # share of the limb length: a joint out by less is a bend of under ~10 degrees


def update(context, obj):
    obj.update_tag()
    context.view_layer.update()
    from .humanoid_visibility import update_visibility
    update_visibility(obj)


def capture(obj, names):
    return {name: obj.pose.bones[name].matrix.copy() for name in names}


def pole_position(matrices, names, distance, fallback, minimum=0.0):
    """Pole point beyond the middle joint. A joint sticking out less than ``minimum`` counts as
    straight and takes the ``fallback`` direction."""
    upper, lower, end = (matrices[n] for n in names)
    a, b, c = (m.translation for m in (upper, lower, end))
    axis = c - a
    if axis.length < 1e-8:
        axis = upper.col[1].to_3d()
    axis.normalize()
    direction = b - a - axis * (b - a).dot(axis)
    if direction.length < max(minimum, distance * 1e-5, 1e-8):
        # Transport the calibrated rest direction with the upper bone, including its twist.
        direction = upper.to_3x3() @ Vector(fallback)
        direction -= axis * direction.dot(axis)
    if direction.length < 1e-8:
        direction = axis.orthogonal()
    return b + direction.normalized() * distance


def match_ik(context, obj, limb, matrices):
    names = limb['bones']
    target = obj.pose.bones[limb['target']]
    pole = obj.pose.bones[limb['pole']]
    offset = Matrix(limb['offset']).to_4x4() if limb.get('offset') else Matrix.Identity(4)
    target.matrix = matrices[names[2]] @ offset
    update(context, obj)
    matrix = pole.matrix.copy()
    minimum = limb['distance'] * STRAIGHT_BULGE if 'bend' in limb else 0.0
    matrix.translation = pole_position(matrices, names, limb['distance'], limb['fallback'], minimum)
    pole.matrix = matrix
    update(context, obj)


def match_fk(context, obj, limb, matrices):
    # Evaluate parents before assigning children; matrix setter otherwise sees stale parents.
    for name in limb['bones']:
        obj.pose.bones[name].matrix = matrices[name]
        update(context, obj)


def calibrate(context, obj, key, limb, matrices):
    """Find the pole angle for arbitrary imported bone roll without editing rest bones.

    One setup-time one-dimensional solve. Use evaluated rotations, because armature
    importers disagree about axes/roll. The result is constant for this rest chain.
    """
    con = obj.pose.bones[limb['bones'][1]].constraints[limb['ik_constraint']]
    obj[blend_key(key)] = 1.0

    def error(angle):
        con.pole_angle = (angle + math.pi) % math.tau - math.pi
        update(context, obj)
        return _pose_error(obj, limb, matrices)

    con.pole_angle = (_best_angle(error) + math.pi) % math.tau - math.pi
    obj[blend_key(key)] = 0.0
    update(context, obj)


def _pose_error(obj, limb, matrices):
    return sum((obj.pose.bones[n].matrix[i][j] - matrices[n][i][j]) ** 2
               for n in limb['bones'][:2] for i in range(3) for j in range(4))


def _best_angle(error):
    step = math.tau / 32
    angle = min((-math.pi + i * step for i in range(32)), key=error)
    lo, hi = angle - step, angle + step
    for _ in range(24):
        a, b = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if error(a) < error(b):
            hi = b
        else:
            lo = a
    return (lo + hi) / 2


def _best_angle_fast(error, samples=7):
    """Pole angle from a few evaluations instead of a search.

    Rotating the pole about the reach axis rotates the solved chain rigidly, so the matrix
    error is a trigonometric polynomial of degree 2 in the angle: 5 coefficients, fitted
    exactly from 7 evaluations by least squares and minimised on a dense grid in plain
    math. The result is checked with one more evaluation; if it is not at least as good as
    the best sample, the legacy search runs instead.
    """
    import numpy as np
    angles = [math.tau * i / samples for i in range(samples)]
    values = [error(a) for a in angles]

    def basis(t):
        t = np.asarray(t, dtype=float)
        return np.stack([np.ones_like(t), np.cos(t), np.sin(t), np.cos(2 * t), np.sin(2 * t)], axis=-1)

    coeffs = np.linalg.lstsq(basis(angles), np.asarray(values), rcond=None)[0]
    grid = np.linspace(-math.pi, math.pi, 7200, endpoint=False)
    best = float(grid[int(np.argmin(basis(grid) @ coeffs))])
    if error(best) <= min(values) + 1e-12:
        return best
    return _best_angle(error)


def fit_pole(context, obj, key, limb, matrices, fast=False):
    """Preserve pre-IK FK twist while matching the pole, with a fixed pole angle.

    Minimal shared-bone rigs retain the original FK channels as their IK basis.
    Fit the pole around the reach axis so animated FK twist does not cause pops.
    Only target/pole transforms need new animation channels.

    ``fast`` replaces the ~80-evaluation search by a trigonometric fit (see _best_angle_fast);
    the legacy search stays available and is also the fallback if the fit does not verify.
    """
    pole = obj.pose.bones[limb['pole']]
    matrix = pole.matrix.copy()
    start = matrices[limb['bones'][0]].translation
    axis = matrices[limb['bones'][2]].translation - start
    if axis.length < 1e-8:
        axis = matrices[limb['bones'][0]].col[1].to_3d()
    axis.normalize()
    center = start + axis * (matrix.translation - start).dot(axis)
    radial = matrix.translation - center
    obj[blend_key(key)] = 1.0

    def error(angle):
        matrix.translation = center + Matrix.Rotation(angle, 3, axis) @ radial
        pole.matrix = matrix
        update(context, obj)
        return _pose_error(obj, limb, matrices)

    error((_best_angle_fast if fast else _best_angle)(error))
    update(context, obj)


def key_pose(obj, names, frame):
    for name in names:
        pb = obj.pose.bones[name]
        rotation = {'QUATERNION': 'rotation_quaternion', 'AXIS_ANGLE': 'rotation_axis_angle'}.get(
            pb.rotation_mode, 'rotation_euler')
        for path in ('location', rotation, 'scale'):
            pb.keyframe_insert(data_path=path, frame=frame, group=name)


def switch_limb(context, obj, key, limb, mode, keyframe=False, matrices=None):
    matrices = matrices or capture(obj, limb['bones'])
    prop = blend_key(key)
    if mode == 'IK':
        match_ik(context, obj, limb, matrices)
        fit_pole(context, obj, key, limb, matrices)
        obj[prop] = 1.0
    else:
        obj[prop] = 0.0
        update(context, obj)
        match_fk(context, obj, limb, matrices)
    update(context, obj)
    if keyframe:
        # Key both representations: later switching/blending has a consistent FK base.
        key_pose(obj, limb['bones'] + [limb['target'], limb['pole']], context.scene.frame_current)
        obj.keyframe_insert(data_path='["' + prop + '"]', frame=context.scene.frame_current,
                            group='Rex IK / FK')
