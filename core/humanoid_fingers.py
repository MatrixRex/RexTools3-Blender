"""Unified hand/finger controller for the humanoid maker.

One controller bone per hand (``REX_FINGERS_<limb>``, child of the hand bone). Its Y scale
curls every assigned finger chain from the rest (open) pose towards a fist:
scale 1.0 = open, ``CLOSED_SCALE`` or below = fully closed. Each finger bone gets one
Transformation constraint, so existing finger animation stays intact and the number of
bones per finger does not matter: a mitten bone, one bone per finger, or full 3-4 bone
fingers all work. Chains are "a root bone plus its single-child descendants".
"""

import math
import re
from mathutils import Vector

CLOSED_SCALE = 0.2          # controller Y scale that gives the full fist
CONSTRAINT = 'Rex Finger Curl'
THUMB_FACTOR = 0.55
# Degrees at full curl, by chain length; extra bones beyond the table are small tip joints.
_ANGLES = {1: (110,), 2: (80, 100), 3: (80, 100, 70)}
_SKIP = {'ik', 'twist', 'helper', 'pole', 'socket', 'attach', 'weapon', 'ctrl', 'ctl', 'control', 'prop'}


def control_name(limb):
    return 'REX_FINGERS_' + limb


def hand_role(limb):
    return 'hand_' + limb[-1]


def _skipped(name):
    return any(token in _SKIP for token in re.split(r'[^a-z0-9]+', name.lower()))


def chain_from(obj, root, blocked=()):
    """Root bone plus descendants while the path stays a single line."""
    names = [root]
    bone = obj.data.bones[root]
    while True:
        kids = [c for c in bone.children if not _skipped(c.name) and c.name not in blocked]
        if len(kids) != 1:
            return names
        bone = kids[0]
        names.append(bone.name)


def guess_thumbs(obj, roots):
    """Flags per root: 'thumb' in the name, else the geometric outlier of 4 or more fingers."""
    flags = ['thumb' in r.lower() for r in roots]
    if any(flags) or len(roots) < 4:
        return flags
    heads = [obj.data.bones[r].head_local for r in roots]
    for i in range(len(roots)):
        rest = [h for j, h in enumerate(heads) if j != i]
        centre = sum(rest, Vector()) / len(rest)
        spread = max((h - centre).length for h in rest)
        if (heads[i] - centre).length > spread * 1.2:
            flags[i] = True
            break
    return flags


def detect_fingers(obj, mapping):
    """{limb: [{'root', 'thumb'}]} from the direct children of each mapped hand."""
    found = {}
    mapped = set(v for v in mapping.values() if v)
    for limb in ('arm_l', 'arm_r'):
        name = mapping.get(hand_role(limb))
        if not name or name not in obj.data.bones:
            continue
        roots = [c.name for c in obj.data.bones[name].children
                 if c.name not in mapped and not _skipped(c.name)]
        if roots:
            found[limb] = [{'root': r, 'thumb': t} for r, t in zip(roots, guess_thumbs(obj, roots))]
    return found


def resolve(obj, mapping, limb, entries):
    """Validate one hand's chains. Returns (chains, errors); chains = [{'bones', 'thumb'}]."""
    errors, chains, seen = [], [], set()
    hand = mapping.get(hand_role(limb))
    if limb not in ('arm_l', 'arm_r'):
        return [], [f'{limb}: finger controllers are for arms only']
    if not hand or hand not in obj.data.bones:
        return [], [f'{limb}: assign the hand bone before adding fingers']
    mapped = set(v for v in mapping.values() if v)
    roots = [e if isinstance(e, str) else e.get('root', '') for e in entries]
    auto = guess_thumbs(obj, [r for r in roots if r in obj.data.bones])
    for entry in entries:
        root = entry if isinstance(entry, str) else entry.get('root', '')
        if root not in obj.data.bones:
            errors.append(f'{limb}: missing finger bone "{root}"')
            continue
        names = chain_from(obj, root, mapped)
        if hand not in {b.name for b in obj.data.bones[root].parent_recursive}:
            errors.append(f'{root}: is not a child of {hand}')
        if root in mapped:
            errors.append(f'{root}: already used for a limb role')
        if seen.intersection(names):
            errors.append(f'{root}: overlaps another finger chain')
        seen.update(names)
        for name in names:
            if obj.pose.bones[name].constraints:
                errors.append(f'{name}: existing constraints need to be resolved before setup')
        thumb = entry.get('thumb') if isinstance(entry, dict) else None
        if thumb is None:
            thumb = auto[[r for r in roots if r in obj.data.bones].index(root)]
        chains.append({'bones': names, 'thumb': bool(thumb)})
    name = control_name(limb)
    if chains and name in obj.data.bones:
        errors.append(f'Reserved control name already exists: {name}')
    return chains, errors


def _frame(obj, side, hand, chains):
    """Finger direction d and palm direction p (armature space, rest pose)."""
    bones = obj.data.bones
    heads = [bones[c['bones'][0]].head_local.copy() for c in chains]
    tips = [bones[c['bones'][-1]].tail_local.copy() for c in chains]
    main = [i for i, c in enumerate(chains) if not c['thumb']] or list(range(len(chains)))
    d = sum(((tips[i] - heads[i]).normalized() for i in main), Vector())
    if d.length < 1e-9:
        d = hand.tail_local - hand.head_local
    d.normalize()
    p = None
    thumbs = [i for i, c in enumerate(chains) if c['thumb']]
    others = [i for i in range(len(chains)) if i not in thumbs]
    if thumbs and others:
        # Anatomical: for a left hand the palm normal is fingers x thumb side, mirrored for right.
        t = heads[thumbs[0]] - sum((heads[i] for i in others), Vector()) / len(others)
        t -= d * t.dot(d)
        if t.length > 1e-9:
            p = d.cross(t) if side == 'l' else t.cross(d)
    if p is None and len(main) >= 2:
        a = max(((heads[j] - heads[i]) for i in main for j in main), key=lambda v: v.length)
        a -= d * a.dot(d)
        if a.length > 1e-9:
            p = d.cross(a)
            if p.dot(obj.matrix_world.to_3x3().inverted_safe() @ Vector((0, 0, -1))) < 0:   # no thumb: assume palms-down rest
                p = -p
    if p is None:
        down = (obj.matrix_world.to_3x3().inverted_safe() @ Vector((0, 0, -1))).normalized()
        p = down - d * down.dot(d)
    if p.length < 1e-9:
        p = d.orthogonal()
    return d, p.normalized()


def plan(obj, mapping, limb, chains):
    """Everything build needs, from the rest pose only (no scene edits)."""
    hand = obj.data.bones[mapping[hand_role(limb)]]
    d, p = _frame(obj, limb[-1], hand, chains)
    axis = d.cross(p).normalized()      # rotating d about this axis moves it towards the palm
    length = max(hand.length, 1e-4)
    centre = (hand.head_local + hand.tail_local) * 0.5
    head = centre - p * length * 0.55
    for chain in chains:
        factor = THUMB_FACTOR if chain['thumb'] else 1.0
        n = len(chain['bones'])
        base = _ANGLES.get(n) or (_ANGLES[3] + (35,) * (n - 3))
        chain['curl'] = []
        for name, deg in zip(chain['bones'], base):
            m = obj.data.bones[name].matrix_local.to_3x3()
            k = max(range(3), key=lambda i: abs(m.col[i].dot(axis)))
            sign = 1.0 if m.col[k].dot(axis) >= 0 else -1.0
            chain['curl'].append((k, sign * math.radians(deg * factor)))
    return {'control': control_name(limb), 'head': head, 'tail': head + d * length * 0.8,
            'up': -p, 'length': length, 'chains': chains}


def create_control(obj, hand_name, spec):
    """Edit mode: add the controller bone under the hand bone."""
    bone = obj.data.edit_bones.new(spec['control'])
    bone.head, bone.tail = spec['head'], spec['tail']
    bone.align_roll(spec['up'])
    bone.parent = obj.data.edit_bones[hand_name]
    bone.use_connect = False
    bone.use_deform = False
    return bone.name


def add_constraints(obj, spec, track):
    """Pose mode: one Transformation constraint per finger bone, driven by controller scale Y."""
    for chain in spec['chains']:
        for name, (axis, angle) in zip(chain['bones'], chain['curl']):
            pb = obj.pose.bones[name]
            con = pb.constraints.new('TRANSFORM')
            track.append((pb, con))
            con.name = CONSTRAINT
            con.target, con.subtarget = obj, spec['control']
            con.owner_space = con.target_space = 'LOCAL'
            con.map_from, con.map_to = 'SCALE', 'ROTATION'
            con.use_motion_extrapolate = False
            con.mix_mode_rot = 'AFTER'
            con.from_min_y_scale, con.from_max_y_scale = CLOSED_SCALE, 1.0
            for letter in 'xyz':
                setattr(con, f'map_to_{letter}_from', 'Y')
                setattr(con, f'to_min_{letter}_rot', 0.0)
                setattr(con, f'to_max_{letter}_rot', 0.0)
            setattr(con, 'to_min_' + 'xyz'[axis] + '_rot', angle)
        chain['constraint'] = CONSTRAINT


def style_control(pb, shape, length, side):
    from .humanoid_shapes import decorate
    pb.rotation_mode = 'QUATERNION'
    pb.lock_location = (True,) * 3
    pb.lock_rotation = (True,) * 3
    pb.lock_rotation_w = True
    pb.lock_rotations_4d = True
    pb.lock_scale = (True, False, True)     # S scales the Y axis only: that is the curl
    decorate(pb, shape, length * 0.3, side)
    pb.custom_shape_scale_xyz = (length * 0.3, length * 0.8, length * 0.3)
    pb.custom_shape_translation = (0.0, length * 0.4, 0.0)


def record(spec):
    """JSON-ready finger section for the rig tag."""
    return {'control': spec['control'],
            'chains': [{'bones': c['bones'], 'thumb': c['thumb'], 'constraint': c['constraint']}
                       for c in spec['chains']]}


def check(obj, fingers):
    """Raise ValueError when a built finger controller was damaged or renamed."""
    if fingers['control'] not in obj.pose.bones:
        raise ValueError('Rig bone missing or renamed: ' + fingers['control'])
    for chain in fingers['chains']:
        for name in chain['bones']:
            if name not in obj.pose.bones:
                raise ValueError('Rig bone missing or renamed: ' + name)
            if chain['constraint'] not in obj.pose.bones[name].constraints:
                raise ValueError('Rig constraint missing: ' + chain['constraint'])


def flip(obj, fingers):
    """Reverse the curl direction of one hand (use when fingers bend backwards)."""
    for chain in fingers['chains']:
        for name in chain['bones']:
            con = obj.pose.bones[name].constraints[chain['constraint']]
            for letter in 'xyz':
                attr = f'to_min_{letter}_rot'
                setattr(con, attr, -getattr(con, attr))


# --- settings <-> fingers dict (UI storage on the armature object) -------------------------

def from_settings(obj):
    out = {}
    for item in obj.rex_humanoid_settings.fingers:
        if item.bone:
            out.setdefault(item.limb, []).append({'root': item.bone, 'thumb': item.thumb})
    return out


def to_settings(obj, fingers):
    items = obj.rex_humanoid_settings.fingers
    items.clear()
    for limb, entries in fingers.items():
        for entry in entries:
            item = items.add()
            item.limb = limb
            item.bone = entry if isinstance(entry, str) else entry['root']
            item.thumb = False if isinstance(entry, str) else bool(entry.get('thumb'))
