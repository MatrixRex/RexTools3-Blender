"""Weapon holding math: weapon frame, hand placement and the live refresh. No bone creation here.

Weapon frame (the frame of the weapon bone): Y runs along the weapon from butt (0) to tip,
Z is the weapon's top, X its right side. The origin is the butt end, centred in the cross-section.

Every grip is a transform G = "where the hand bone sits in the weapon frame":
* hand follows weapon: grip bone = G (then the IK control offset),
* weapon follows hand: mount bone (child of the hand) = G inverted.
"""

import json
import math

from mathutils import Matrix, Vector

from . import humanoid_fingers as hands
from . import humanoid_orient as orient

TAG = 'rex_weapon_hold_tag'
SLOTS = ('r', 'l')
HAND_LED = ('ONE', 'TWO_HAND', 'BOW')   # the weapon follows the main hand


def other(side):
    return 'l' if side == 'r' else 'r'


def read(obj):
    """{slot: record} of the holds set up on ``obj``."""
    return json.loads(obj[TAG]) if obj and TAG in obj else {}


def write(obj, data):
    if data:
        obj[TAG] = json.dumps(data)
    elif TAG in obj:
        del obj[TAG]


def attached_to(obj, pbone, weapon):
    """True when ``pbone`` (an arm control) is locked to the bone ``weapon`` or one of its grips."""
    for con in pbone.constraints:
        if con.mute or con.type not in {'CHILD_OF', 'COPY_TRANSFORMS'}:
            continue
        if con.type == 'CHILD_OF' and con.subtarget == weapon:
            return True
        grip = obj.data.bones.get(con.subtarget) if con.type == 'COPY_TRANSFORMS' else None
        if grip is not None and grip.parent is not None and grip.parent.name == weapon:
            return True
    return False


def animated_weapon(obj):
    """(bone, hand) a cycle generator should use: the hold control of the first hold, and
    'BOTH' / 'LEFT' / 'RIGHT' for the arms that carry it. ('', 'NONE') without a hold."""
    for slot, record in read(obj).items():
        both = record['type'] != 'ONE'
        return record['control'], 'BOTH' if both else {'r': 'RIGHT', 'l': 'LEFT'}[slot]
    return '', 'NONE'


def helper_bones(obj):
    """Bones the sliders and constraints of the holds drive. Cycle generators must not key them:
    a key would override the sliders."""
    names = set()
    for record in read(obj).values():
        names.update(record.get('grips', {}).values())
        names.update(record[k] for k in ('mount', 'swap', 'draw', 'holster') if record.get(k))
    return names


def following_hands(hold_type, side):
    """Hands whose IK control follows the weapon."""
    if hold_type == 'TWO_WEAPON':
        return [side, other(side)]
    return [other(side)] if hold_type in ('TWO_HAND', 'BOW') else []


# --- weapon mesh --------------------------------------------------------------------------

def mesh_parts(weapon):
    return [o for o in [weapon, *weapon.children_recursive] if o.type == 'MESH']


def mesh_bounds(weapon, base):
    """(low, high) of the weapon (and mesh children) in the space of ``base`` (a world matrix of it)."""
    inv = weapon.matrix_world.inverted_safe()
    points = []
    for part in mesh_parts(weapon):
        m = base @ inv @ part.matrix_world
        points += [m @ Vector(c) for c in part.bound_box]
    if not points:
        points = [base.translation.copy()]
    return (Vector(min(p[i] for p in points) for i in range(3)),
            Vector(max(p[i] for p in points) for i in range(3)))


def mesh_fit(low, high, base, flip, roll, scale):
    """(matrix, length): ``matrix`` places the weapon object in the weapon frame.

    ``base`` is the weapon's world matrix before attaching; ``low``/``high`` its bounds with that
    rotation and scale. The longest side becomes the weapon axis, the second longest points up.
    """
    rot = base.copy()
    rot.translation = Vector()
    size = high - low
    order = sorted(range(3), key=lambda i: -size[i])
    y = Vector((0, 0, 0))
    y[order[0]] = -1.0 if flip else 1.0
    z = Vector((0, 0, 0))
    z[order[1]] = 1.0
    z = Matrix.Rotation(roll, 3, y) @ z
    to_frame = Matrix((y.cross(z), y, z)).to_4x4()      # rows: frame axes
    corners = [to_frame @ Vector((a, b, c)) for a in (low.x, high.x) for b in (low.y, high.y)
               for c in (low.z, high.z)]
    lo = Vector(min(p[i] for p in corners) for i in range(3))
    hi = Vector(max(p[i] for p in corners) for i in range(3))
    butt = Vector(((lo.x + hi.x) * 0.5, lo.y, (lo.z + hi.z) * 0.5))
    matrix = Matrix.Scale(scale, 4) @ Matrix.Translation(-butt) @ to_frame @ rot
    return matrix, (hi.y - lo.y) * scale


# --- hands --------------------------------------------------------------------------------

def hand_chains(info, side):
    limb = info['limbs'].get('arm_' + side, {})
    return limb.get('fingers', {}).get('chains')


def hand_shape(obj, info, side):
    """Rest-pose facts of one hand: finger direction d, palm normal p, palm length (armature space)."""
    limb = info['limbs']['arm_' + side]
    hand = obj.data.bones[limb['bones'][2]]
    chains = hand_chains(info, side)
    if chains:
        d, p = hands._frame(obj, side, hand, chains)
        roots = [obj.data.bones[c['bones'][0]].head_local for c in chains if not c['thumb']]
        roots = roots or [obj.data.bones[chains[0]['bones'][0]].head_local]
        length = (sum(roots, Vector()) / len(roots) - hand.head_local).length
    else:
        d = (hand.tail_local - hand.head_local).normalized()
        down = Vector((0, 0, -1))
        p = (down - d * down.dot(d)).normalized()
        length = hand.length
    return hand, d, p, max(length, hand.length)


def _triad(side, d, p):
    d = d.normalized()
    p = (p - d * p.dot(d)).normalized()
    t = p.cross(d) if side == 'l' else d.cross(p)       # thumb side
    return Matrix((d, p, t)).transposed()


def grip_matrix(obj, info, side, length, radius, position, offset, side_offset, twist, tilt):
    """G for one hand. At zero twist and tilt: palm on the hand's own side of the weapon, thumb
    towards the tip, fingers down. Positive twist turns the palm up (under the weapon) for both
    hands, tilt 90 degrees stands the hand upright on a pistol grip."""
    hand, d, p, palm = hand_shape(obj, info, side)
    mirror = 1.0 if side == 'r' else -1.0
    turn = Matrix.Rotation(tilt, 3, 'X') @ Matrix.Rotation(twist * mirror, 3, 'Y')
    target_p = turn @ Vector((-mirror, 0, 0))
    target_d = turn @ Vector((0, 0, -1))
    rot = _triad(side, target_d, target_p) @ _triad(side, d, p).transposed()
    # The point of the hand that touches the handle's axis: near the finger roots, one radius in.
    contact = d * palm * 0.8 + p * radius
    point = Vector((side_offset, position * length, offset))
    matrix = (rot @ hand.matrix_local.to_3x3().normalized()).to_4x4()
    matrix.translation = point - rot @ contact
    return matrix


def control_offset(info, side):
    limb = info['limbs']['arm_' + side]
    return Matrix(limb['offset']).to_4x4() if limb.get('offset') else Matrix.Identity(4)


# --- live refresh -------------------------------------------------------------------------

def set_relative(obj, name, wanted):
    """Pose ``name`` so that it sits at ``wanted`` relative to its parent (pose channels only)."""
    bone = obj.data.bones[name]
    rest = bone.parent.matrix_local.inverted() @ bone.matrix_local if bone.parent else bone.matrix_local
    obj.pose.bones[name].matrix_basis = rest.inverted() @ wanted


def _grips(obj, info, slot, length, s):
    """(G main, G off) for the current slider values of slot settings ``s``."""
    main = lambda side: grip_matrix(obj, info, side, length, s.radius, s.main_pos, s.main_offset,
                                    s.main_side, s.main_twist, s.main_tilt)
    off = grip_matrix(obj, info, other(slot), length, s.radius, s.off_pos, s.off_offset,
                      s.off_side, s.off_twist, s.off_tilt)
    return main, off


def refresh(obj, info, slot):
    """Re-apply the sliders of one set-up hold: mount, grips, weapon mesh and finger curl."""
    data = read(obj).get(slot)
    if not data:
        return
    s = getattr(obj.rex_weapon_hold, 'slot_' + slot)
    weapon = s.weapon
    length = data['length']
    if weapon is not None and data.get('mesh') and weapon.name == data['mesh']['name']:
        mesh = data['mesh']
        fit, length = mesh_fit(Vector(mesh['low']), Vector(mesh['high']), Matrix(mesh['world']),
                               s.flip, s.roll, s.scale)
        bone = obj.data.bones[data['bone']]
        weapon.matrix_parent_inverse = Matrix.Identity(4)
        weapon.matrix_basis = Matrix.Translation((0, -bone.length, 0)) @ fit
    main, off = _grips(obj, info, slot, length, s)
    hold = data['type']
    if hold in HAND_LED:
        set_relative(obj, data['mount'], main(slot).inverted())
    if data.get('swap'):
        set_relative(obj, data['swap'], main(other(slot)).inverted())
    for side, name in data['grips'].items():
        grip = main(side) if side == slot else off
        set_relative(obj, name, grip @ control_offset(info, side))
    if data.get('draw'):
        drawn = off.copy()
        drawn.translation += Vector((0, 0, -s.draw_length))
        set_relative(obj, data['draw'], drawn @ control_offset(info, other(slot)))
    for side in ([slot, other(slot)] if hold != 'ONE' else [slot]):
        limb = info['limbs']['arm_' + side]
        if 'fingers' not in limb:
            continue
        curl = s.main_curl if side == slot else s.off_curl
        obj.pose.bones[limb['fingers']['control']].scale.y = 1.0 - (1.0 - hands.CLOSED_SCALE) * curl
    obj.update_tag()


def character_axes(obj, info):
    """(forward, up, right) of the character in armature space."""
    mapping = info['mapping']
    up = (obj.matrix_world.to_3x3().inverted_safe() @ Vector((0, 0, 1))).normalized()
    if mapping.get('foot_l'):
        forward = orient.foot_frame(obj, mapping, 'leg_l').col[1].copy()
        if mapping.get('foot_r'):
            forward += orient.foot_frame(obj, mapping, 'leg_r').col[1]
    else:
        forward = obj.matrix_world.to_3x3().inverted_safe() @ Vector((0, -1, 0))
    forward -= up * forward.dot(up)
    forward.normalize()
    return forward, up, forward.cross(up).normalized()
