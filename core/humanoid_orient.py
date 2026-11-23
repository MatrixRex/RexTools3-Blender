"""Generalised IK control orientation: flat feet, palm-aligned hands.

The IK target keeps the end bone's position but gets a clean frame (feet flat on the world
floor and pointing along the foot, hands with Y along the fingers and Z out of the back of
the hand). The end bone still has to follow with its own rest orientation, so each aligned
control gets one hidden child bone, ``REX_IKR_<limb>``, created with the end bone's exact
rest orientation; the end bone copies that helper's rotation (a constant offset, no maths).
"""

from mathutils import Matrix, Vector

from . import humanoid_fingers as hands


def helper_name(limb):
    return 'REX_IKR_' + limb


def _basis(y, z):
    """Right-handed frame (columns x, y, z) with Y along ``y`` and Z as close to ``z`` as possible."""
    y = y.normalized()
    x = y.cross(z)
    if x.length < 1e-9:
        x = y.orthogonal()
    x.normalize()
    return Matrix((x, y, x.cross(y).normalized())).transposed()


def foot_frame(obj, mapping, key):
    rot = obj.matrix_world.to_3x3()
    inv = rot.inverted_safe()
    up = (inv @ Vector((0, 0, 1))).normalized()
    foot = obj.data.bones[mapping['foot_' + key[-1]]]
    d = rot @ (foot.tail_local - foot.head_local)
    flat = Vector((d.x, d.y, 0.0))
    if flat.length < d.length * 0.3:
        # Foot bone points mostly down: use the character's facing instead.
        left, right = mapping.get('thigh_l'), mapping.get('thigh_r')
        lateral = Vector()
        if left and right:
            lateral = rot @ (obj.data.bones[left].head_local - obj.data.bones[right].head_local)
            lateral.z = 0.0
        flat = lateral.cross(Vector((0, 0, 1))) if lateral.length > 1e-9 else Vector((0, -1, 0))
    return _basis(inv @ flat.normalized(), up)


def palm_frame(obj, mapping, key, chains=None):
    hand = obj.data.bones[mapping['hand_' + key[-1]]]
    if chains:
        d, p = hands._frame(obj, key[-1], hand, chains)
    else:
        d = (hand.tail_local - hand.head_local).normalized()
        down = (obj.matrix_world.to_3x3().inverted_safe() @ Vector((0, 0, -1))).normalized()
        p = down - d * down.dot(d)
        if p.length < 1e-9:
            p = d.orthogonal()
    return _basis(d, -p.normalized())


def limb_frame(obj, mapping, key, chains=None):
    return foot_frame(obj, mapping, key) if key.startswith('leg') else palm_frame(obj, mapping, key, chains)


def offset(rest_end, frame):
    """Rotation taking the control's frame to the end bone's rest frame, as nested lists."""
    m = rest_end.to_3x3().inverted() @ frame
    return [list(row) for row in m]
