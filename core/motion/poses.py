"""Named poses: a built-in semantic library per rig type, plus Blender pose assets by name.

Library channels (canonical body axes, so one definition fits any humanoid rig):
  pelvis: drop / fwd / side (share of leg length), bend / turn / tilt (degrees)
  spine, chest, neck, head: bend (forward), turn (to own left), tilt (to own left), degrees
  limb bones: aim [out, fwd, up] - direction in the body frame; "out" is away from the midline.
A role without a side suffix applies to both sides; ``upper_arm_r`` etc. override one side.
Roles a pose leaves out keep the previous beat's pose (poses layer).
"""

import math

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import channels
from .qmath import axis_angle, blend

HUMANOID = {
    'stand': {
        'pelvis': {'drop': 0.012}, 'spine': {}, 'chest': {}, 'neck': {}, 'head': {},
        'upper_arm': {'aim': [0.28, 0.04, -1]}, 'forearm': {'aim': [0.14, 0.22, -1]},
        'hand': {'aim': [0.1, 0.2, -1]}, 'thigh': {'aim': [0.04, 0.05, -1]}, 'shin': {'aim': [0.02, -0.04, -1]},
    },
    'idle': {
        'pelvis': {'drop': 0.02}, 'spine': {'bend': 3}, 'chest': {'bend': 2}, 'neck': {}, 'head': {'bend': 2},
        'upper_arm': {'aim': [0.3, 0.06, -1]}, 'forearm': {'aim': [0.16, 0.3, -1]},
        'hand': {'aim': [0.12, 0.28, -1]}, 'thigh': {'aim': [0.05, 0.08, -1]},
    },
    'crouch': {
        'pelvis': {'drop': 0.3, 'bend': 22}, 'spine': {'bend': 14}, 'chest': {'bend': 10},
        'neck': {'bend': -12}, 'head': {'bend': -22},
        'upper_arm': {'aim': [0.22, -0.55, -0.8]}, 'forearm': {'aim': [0.15, -0.35, -0.9]},
        'hand': {'aim': [0.12, -0.3, -0.95]}, 'thigh': {'aim': [0.1, 0.6, -0.8]}, 'shin': {'aim': [0.03, -0.3, -0.95]},
    },
    'extend': {
        'pelvis': {'drop': -0.02, 'bend': -4}, 'spine': {'bend': -8}, 'chest': {'bend': -6},
        'neck': {'bend': 4}, 'head': {'bend': 6},
        'upper_arm': {'aim': [0.16, 0.55, 0.82]}, 'forearm': {'aim': [0.1, 0.35, 0.93]},
        'hand': {'aim': [0.08, 0.3, 0.95]}, 'thigh': {'aim': [0.03, 0.04, -1]}, 'shin': {'aim': [0.02, -0.12, -1]},
        'foot': {'aim': [0, 0.45, -0.9]},
    },
    'tuck': {
        'pelvis': {'bend': 10}, 'spine': {'bend': 14}, 'chest': {'bend': 8}, 'neck': {'bend': -6}, 'head': {'bend': -10},
        'upper_arm': {'aim': [0.6, 0.35, 0.3]}, 'forearm': {'aim': [0.5, 0.55, 0.45]},
        'hand': {'aim': [0.45, 0.6, 0.4]}, 'thigh': {'aim': [0.1, 0.8, -0.55]}, 'shin': {'aim': [0.05, -0.2, -1]},
        'foot': {'aim': [0, 1, -0.35]},
    },
    'land': {
        'pelvis': {'drop': 0.04, 'bend': 6}, 'spine': {'bend': 6}, 'chest': {'bend': 4}, 'neck': {}, 'head': {'bend': -4},
        'upper_arm': {'aim': [0.65, 0.3, 0.25]}, 'forearm': {'aim': [0.55, 0.4, 0.35]},
        'hand': {'aim': [0.5, 0.45, 0.3]}, 'thigh': {'aim': [0.06, 0.3, -1]}, 'shin': {'aim': [0.03, -0.05, -1]},
    },
    'absorb': {
        'pelvis': {'drop': 0.33, 'bend': 28}, 'spine': {'bend': 16}, 'chest': {'bend': 12},
        'neck': {'bend': -12}, 'head': {'bend': -24},
        'upper_arm': {'aim': [0.45, 0.45, -0.6]}, 'forearm': {'aim': [0.3, 0.65, -0.5]},
        'hand': {'aim': [0.25, 0.7, -0.5]}, 'thigh': {'aim': [0.1, 0.65, -0.75]}, 'shin': {'aim': [0.03, -0.3, -0.95]},
    },
    'fight_stance': {
        'pelvis': {'drop': 0.08, 'turn': -25}, 'spine': {'bend': 6, 'turn': 8}, 'chest': {'bend': 4, 'turn': 7},
        'neck': {'turn': 5}, 'head': {'turn': 5, 'bend': -4},
        'upper_arm': {'aim': [0.3, 0.65, -0.6]}, 'forearm': {'aim': [-0.2, 0.35, 0.9]},
        'hand': {'aim': [-0.15, 0.5, 0.85]}, 'thigh': {'aim': [0.12, 0.2, -1]},
    },
    'punch_r_wind': {
        'pelvis': {'drop': 0.1, 'turn': -32}, 'spine': {'turn': -6, 'bend': 4}, 'chest': {'turn': -10, 'bend': 3},
        'neck': {'turn': 22}, 'head': {'turn': 22, 'bend': -4},
        'upper_arm_r': {'aim': [0.3, -0.2, -0.93]}, 'forearm_r': {'aim': [-0.1, 0.75, 0.6]},
        'hand_r': {'aim': [-0.1, 0.8, 0.55]},
    },
    'punch_r': {
        'pelvis': {'drop': 0.06, 'turn': 12, 'fwd': 0.08}, 'spine': {'turn': 10, 'bend': 6}, 'chest': {'turn': 14, 'bend': 4},
        'neck': {'turn': -12}, 'head': {'turn': -14},
        'upper_arm_r': {'aim': [-0.12, 1, 0.08]}, 'forearm_r': {'aim': [-0.08, 1, 0.06]},
        'hand_r': {'aim': [-0.06, 1, 0.05]},
        'upper_arm_l': {'aim': [0.3, 0.5, -0.75]}, 'forearm_l': {'aim': [-0.2, 0.3, 0.9]},
    },
    'wave_r_up': {
        'chest': {'tilt': 4}, 'head': {'tilt': 5, 'turn': -6},
        'upper_arm_r': {'aim': [0.85, 0.15, 0.5]}, 'forearm_r': {'aim': [0.2, 0.15, 1]}, 'hand_r': {'aim': [0.12, 0.1, 1]},
    },
    'wave_r_in': {
        'upper_arm_r': {'aim': [0.85, 0.15, 0.5]}, 'forearm_r': {'aim': [-0.3, 0.15, 0.95]}, 'hand_r': {'aim': [-0.4, 0.1, 0.9]},
    },
    'wave_r_out': {
        'upper_arm_r': {'aim': [0.85, 0.15, 0.48]}, 'forearm_r': {'aim': [0.65, 0.15, 0.78]}, 'hand_r': {'aim': [0.72, 0.1, 0.7]},
    },
}
LIBRARIES = {'humanoid': HUMANOID}
SPINE_CHANNELS = ('bend', 'turn', 'tilt')


def names(rig_id):
    return sorted(LIBRARIES.get(rig_id, {}))


def _sides(role):
    if role.endswith(('_l', '_r')):
        return [role]
    return [role + '_l', role + '_r'] if role not in ('pelvis', 'spine', 'chest', 'neck', 'head', 'root') else [role]


def expand(entry, add=None):
    """{full role: channels} with side-specific keys overriding shared ones, and ``add`` merged in."""
    out = {}
    for key in sorted(entry, key=lambda k: k.endswith(('_l', '_r'))):
        for role in _sides(key):
            out.setdefault(role, {}).update(entry[key])
    for key, chans in (add or {}).items():
        for role in _sides(key):
            merged = out.setdefault(role, {})
            for ch, v in chans.items():
                if ch == 'aim' or ch not in merged:
                    merged[ch] = v
                else:
                    merged[ch] = merged[ch] + v   # 'add' on a number is additive
    return out


def _rot(chans, turn_extra=0.0):
    up, left, back = (0, 0, 1), (1, 0, 0), (0, 1, 0)
    return (axis_angle(up, chans.get('turn', 0.0) + turn_extra) @ axis_angle(left, chans.get('bend', 0.0))
            @ axis_angle(back, chans.get('tilt', 0.0)))


def heading(rig, degrees):
    return Matrix.Rotation(math.radians(degrees), 3, rig.up)


def apply_library(rig, base, entry, add, beat):
    """New Pose: ``base`` with the library pose ``entry`` layered on top."""
    pose = base.copy()
    chans = expand(entry, add)
    face = heading(rig, beat['dir'])
    root = rig.ad.root
    if root in chans or beat['dir']:
        c = chans.get(root, {})
        L = rig.leg_len
        pose.off = (rig.up * (-c.get('drop', 0.0) * L) + face @ (rig.fwd * (c.get('fwd', 0.0) * L))
                    + face @ (rig.left * (c.get('side', 0.0) * L)))
        pose.rot[root] = rig.sem_basis(root, _rot(c, beat['dir']))
    for role in rig.ad.spine:
        if role in chans and rig.has(role):
            pose.rot[role] = rig.sem_basis(role, _rot(chans[role]))
    aims = [r for r in rig.order_roles() if r in chans and 'aim' in chans[r] and rig.has(r)]
    for role in aims:
        x, f, u = chans[role]['aim']
        out = 1.0 if role.endswith('_l') else -1.0
        direction = face @ rig.canon((x * out, -f, u))
        pose.rot[role] = rig.aim_basis(rig.fk(pose), role, direction)
    return pose


def asset_pose(rig, name):
    """Pose from a Blender pose asset (an Action marked as asset) called ``name``, or None."""
    action = bpy.data.actions.get(name)
    if action is None or getattr(action, 'asset_data', None) is None:
        return None
    from .. import action_fcurves
    fcs = action_fcurves.list_fcurves(action)
    frames = [k.co.x for fc in fcs for k in fc.keyframe_points]
    if not frames:
        return None
    frame = min(frames)
    chans = channels.capture(rig, None)   # unkeyed channels: current pose
    for fc in fcs:
        if not fc.data_path.startswith('pose.bones["'):
            continue
        bone, _, prop = fc.data_path[len('pose.bones["'):].partition('"].')
        if (bone, prop, fc.array_index) in chans:
            chans[(bone, prop, fc.array_index)] = fc.evaluate(frame)
    return channels.to_pose(rig, chans)


def scale_from(prev, pose, amount, rig):
    """Pose ``amount`` of the way from ``prev`` to ``pose`` (1 = as written, >1 = bigger)."""
    if abs(amount - 1.0) < 1e-6:
        return pose
    out = pose.copy()
    for role, q in pose.rot.items():
        out.rot[role] = blend(prev.rot.get(role, Quaternion()), q, amount)
    out.off = prev.off.lerp(pose.off, amount)
    return out


NUMERIC = ('drop', 'fwd', 'side', 'bend', 'turn', 'tilt')


def exaggerate_channels(chans, prev, amount):
    """Push pelvis/spine numbers further along their change from the previous library beat."""
    out = {role: dict(c) for role, c in chans.items()}
    for role, c in out.items():
        if 'aim' in c:
            continue
        before = prev.get(role, {})
        for key in NUMERIC:
            if key in c:
                c[key] = before.get(key, 0.0) + (c[key] - before.get(key, 0.0)) * (1.0 + amount)
    return out


def resolve(rig, beats, captures, warnings, exaggeration=0.0, stance_ctx=None):
    """One Pose per beat. ``captures``: {'@start': chans, frame: chans for locked beats}."""
    lib = LIBRARIES.get(rig.ad.id, {})
    start = channels.to_pose(rig, captures['@start'])
    out, prev, prev_move, prev_chans = [], start, Vector((0.0, 0.0, 0.0)), None
    for beat in beats:
        name = beat['pose']
        if name == '@start':
            pose, prev_move, prev_chans = start.copy(), Vector((0.0, 0.0, 0.0)), None
        elif name.startswith('@locked'):
            pose, prev_move, prev_chans = channels.to_pose(rig, captures[beat['f']]), Vector((0.0, 0.0, 0.0)), None
        elif name == 'stance':
            from . import stance
            if stance_ctx is None:
                stance_ctx = stance.Context(rig, {}, None)
            pose, prev_chans = stance.build(rig, stance_ctx, start, beat['add']), None
            move = beat.get('move') or (0.0, 0.0)
            prev_move = (rig.left * move[0] + rig.fwd * move[1]) / rig.world_scale
            pose.off += prev_move
        else:
            pose = asset_pose(rig, name)
            if pose is None:
                if name not in lib:
                    raise ValueError(f'beat {beat["index"]}: unknown pose {name!r} (library: {", ".join(sorted(lib))})')
                base = prev.copy()
                base.off -= prev_move
                chans = expand(lib[name], beat['add'])
                if exaggeration > 0.0 and prev_chans is not None and beat['role'] != 'settle':
                    chans = exaggerate_channels(chans, prev_chans, exaggeration)
                pose = apply_library(rig, base, chans, None, beat)
                prev_chans = expand(lib[name], beat['add'])
            elif beat['add']:
                warnings.append(f'beat {beat["index"]}: "add" is ignored on pose assets')
            move = beat.get('move') or (0.0, 0.0)
            prev_move = (rig.left * move[0] + rig.fwd * move[1]) / rig.world_scale
            pose.off += prev_move
            pose = scale_from(prev, pose, beat['amount'], rig)
        out.append(pose)
        prev = pose
    return start, out
