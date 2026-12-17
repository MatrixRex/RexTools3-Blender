"""Run the motion pipeline on an armature and key the result into its action.

    report = bake(context, armature, spec)       # spec: dict, JSON text or .json path
    report = rebake(context, armature)           # the spec stored on the active action

The report (also stored on the action as ``rex_motion_qc``) is the QC JSON from qc.report.
"""

import json
import math

import bpy
from mathutils import Matrix, Vector

from .. import humanoid_map
from . import channels, ik, poses, qc, rigs, secondary, stages, toon
from . import spec as specs



def _active_action(obj):
    ad = obj.animation_data
    return ad.action if ad else None


def _pin(values, pins, beats):
    """Make pinned frames exact; spread each correction smoothly up to the neighbouring beats."""
    n = len(values)
    goals = {}
    for f, target in sorted(pins.items()):
        solved = values[f]
        goal = {}
        for key, v in target.items():
            if key not in solved:
                continue
            goal[key] = v
        for (bone, prop, i) in list(goal):   # same rotation, closest representation
            if prop == 'rotation_quaternion' and i == 0:
                dot = sum(goal[(bone, prop, j)] * solved[(bone, prop, j)] for j in range(4))
                if dot < 0.0:
                    for j in range(4):
                        goal[(bone, prop, j)] = -goal[(bone, prop, j)]
            elif prop == 'rotation_euler':
                d = goal[(bone, prop, i)] - solved[(bone, prop, i)]
                goal[(bone, prop, i)] -= round(d / math.tau) * math.tau
        resid = {k: goal[k] - solved[k] for k in goal}
        left, right = stages.pin_window(beats, f, n)
        for k in range(-left + 1, right):
            g = f + k
            if not 0 <= g < n:
                continue
            w = stages.pin_weight(k, left, right)
            row = values[g]
            for key, r in resid.items():
                row[key] += r * w
        for key, v in goal.items():
            values[f][key] = v   # exact, no float drift from the additions above
        for k in range(-left + 1, right):   # keep squash/stretch volume exact inside the blend
            row = values[f + k] if 0 <= f + k < n else None
            if row is None or k == 0:
                continue
            for (bone, prop, i) in [key for key in resid if key[1] == 'scale' and key[2] == 1]:
                x, z = row.get((bone, 'scale', 0)), row.get((bone, 'scale', 2))
                if x is not None and z is not None and abs(x - z) < 1e-6 and row[(bone, 'scale', 1)] > 1e-3:
                    row[(bone, 'scale', 0)] = row[(bone, 'scale', 2)] = row[(bone, 'scale', 1)] ** -0.5
        goals[f] = goal
    return goals


def _key_frames(n, beats, pins, on_twos):
    if not on_twos:
        return list(range(n))
    keep = set(range(0, n, 2)) | {b['f'] for b in beats if b['f'] < n} | set(pins) | {n - 1}
    return sorted(keep)


def _ik_to_fk(obj, start, end, warnings):
    """Rex humanoid rigs: key IK blend 0 over the range so the FK keys show."""
    from ..walk_cycle_autofill import rex_info
    info = rex_info(obj)
    if not info:
        return
    switched = []
    for limb in info.get('limbs', {}):
        prop = humanoid_map.blend_key(limb)
        if prop in obj and obj[prop] > 1e-6:
            obj[prop] = 0.0
            for f in (start, end):
                obj.keyframe_insert(data_path=f'["{prop}"]', frame=f, group='Rex IK / FK')
            switched.append(limb)
    if switched:
        warnings.append('Rex IK switched to FK for ' + ', '.join(switched) + ' (motion is keyed on FK bones)')


def spec_first_is_start(full):
    return full['beats'][0]['pose'] == '@start' and full['beats'][0]['f'] == 0


def solve(context, obj, raw):
    """Run every stage. Returns (rig, spec, dense, values, keyframes, qc inputs) without writing keys."""
    full, warnings = specs.normalize(raw)
    adapter = rigs.adapter(full['rig'])
    rig = rigs.RigModel(obj, adapter, adapter.mapping(obj, full.get('map')))
    start = full['start']
    action = _active_action(obj)
    use_current = action is None or context.scene.frame_current == start
    captures = {'@start': channels.capture(rig, None if use_current else start)}
    beats, air = stages.timing(full, rig, warnings)
    pins = {0: captures['@start']} if spec_first_is_start(full) else {}
    for b in beats:
        if b['pose'].startswith('@locked'):
            if action is None:
                raise ValueError(f'beat {b["index"]}: @locked needs keys in the active action')
            frame = start + b['f']
            if not channels.keyed_at(rig, frame):
                warnings.append(f'beat {b["index"]}: no key on frame {frame}; locking the evaluated pose')
            captures[b['f']] = channels.capture(rig, frame)
            pins[b['f']] = captures[b['f']]

    t = full['toon']
    from . import stance, weapon as weapons
    wdata = weapons.stored(obj) if rig.has('weapon') else None
    ctx = stance.Context(rig, full, wdata) if (wdata or any(b['pose'] == 'stance' for b in beats)) else None
    if ctx is not None:
        rig.support_bias = ('l' if ctx.ws > 0 else 'r', 0.6)
    start_pose, key_poses = poses.resolve(rig, beats, captures, warnings, t.get('exaggeration', 0.0), ctx)
    dense = stages.spacing(rig, beats, key_poses, t.get('arc', 0.15))
    skip = {air['i_land'], air['i_land'] + 1} if air else set()
    stages.overshoot(rig, beats, key_poses, dense, t.get('overshoot', 0.0), skip,
                     {air['i_take']} if air else set())   # takeoff flows straight into the flight
    n = len(dense)
    contact = stages.contacts(n, air)
    weight = ik.weights(n, contact, air)
    phys = full['physics']
    locks, misses = [], {}
    if phys.get('foot_lock', True):
        locks = ik.lock_targets(rig, beats, dense, contact)
        ik.foot_lock(rig, dense, locks, weight, air)
    com_extra = None
    if ctx is not None and ctx.weapon and rig.has('weapon'):
        com_local = Vector(ctx.weapon['com'])

        def com_extra(pose, M):
            if 'weapon' not in pose.aux:
                return ()
            loc, q = pose.aux['weapon']
            w = M[rig.map[ctx.anchor]] @ (Matrix.Translation(loc) @ q.to_matrix().to_4x4())
            return ((w @ com_local, ctx.weapon['mass']),)
    rig.com_extra = com_extra
    stages.balance(rig, dense, contact, air, float(phys.get('balance', 0.8)), locks, com_extra)
    flight = stages.ballistic(rig, full, beats, air, dense)
    pin_poses = {f: (start_pose if f == 0 else channels.to_pose(rig, c)) for f, c in pins.items()}
    stages.pin_poses(dense, pin_poses, beats)
    if phys.get('foot_lock', True):
        locks = ik.lock_targets(rig, beats, dense, contact)
        misses = ik.foot_lock(rig, dense, locks, weight, air)
    held = stance.holding(ctx) if ctx is not None else set()
    sec = dict(full.get('secondary') or {})
    if held and 'arms' in sec:   # arms on the weapon are placed by the grips, not by springs
        arms = sec.pop('arms')
        for side in ('l', 'r'):
            if side not in held:
                sec['arm_' + side] = arms
    secondary.springs(rig, dense, dict(full, secondary=sec))
    stages.com_flight(rig, full, air, dense)   # after the springs: arms moved the centre of mass
    grip_err = 0.0
    if held:
        for pose in dense:
            for miss, err in stance.attach(rig, ctx, pose).values():
                grip_err = max(grip_err, err)
    clamped = ik.clamp_hinges(rig, dense, {'forearm_' + s for s in held})
    squash = toon.squash_stretch(rig, dense, contact, full['fps'], t.get('squash_stretch', 0.0))
    smears = toon.smear(rig, dense, full['fps'], int(t.get('smear', 0)))

    values, prev = [], None
    for pose in dense:
        prev = channels.from_pose(rig, pose, prev)
        values.append(prev)
    pinned = _pin(values, pins, beats)
    frames = _key_frames(n, beats, pins, full.get('on_twos'))
    extra = {'beats': [f'{b["pose"]}@{start + b["f"]}' for b in beats], 'warnings': warnings}
    if squash:
        extra['squash_range'] = [round(min(squash), 3), round(max(squash), 3)]
    if smears:
        extra['smear'] = smears
    if clamped:
        extra['elbow_clamps'] = clamped
    if held:
        extra['grip_error_cm'] = round(grip_err * rig.world_scale * 100, 2)
        extra['weapon'] = {k: (round(ctx.weapon[k], 3) if isinstance(ctx.weapon[k], float) else ctx.weapon[k])
                           for k in ('hold', 'kind', 'carry', 'mass')}
        extra['stance'] = {'weight': 'l' if ctx.ws > 0 else 'r', 'build': round(ctx.build, 2),
                           'energy': round(ctx.energy, 2), 'load': round(ctx.load, 3)}
    return dict(rig=rig, spec=full, beats=beats, dense=dense, values=values, frames=frames, contact=contact,
                locks=locks, weight=weight, flight=flight, misses=misses, pinned=pinned, extra=extra,
                warnings=warnings, start=start)


def bake(context, obj, source, name=None):
    if obj is None or obj.type != 'ARMATURE':
        raise ValueError('Select an armature')
    if obj.mode == 'EDIT':
        raise ValueError('Leave Edit Mode first')
    raw = specs.loads(source)
    r = solve(context, obj, raw)
    start, n = r['start'], len(r['dense'])
    action = _active_action(obj)
    if action is None:
        obj.animation_data_create()
        action = bpy.data.actions.new(name or raw.get('name') or obj.name + '_motion')
        obj.animation_data.action = action
    keys = list(r['values'][0])
    series = {k: [row[k] for row in r['values']] for k in keys}
    interp = 'CONSTANT' if r['spec'].get('on_twos') else 'BEZIER'
    channels.write(obj, series, start, r['frames'], interp, clear_range=(start, start + n - 1))
    _ik_to_fk(obj, start, start + n - 1, r['warnings'])
    fcs = channels.fcurve_map(obj)
    pinned = {}
    for f, goal in r['pinned'].items():   # read the keys back: locked frames must be exact
        err = 0.0
        for (bone, prop, i), v in goal.items():
            fc = fcs.get((channels.path(bone, prop), i))
            if fc is not None:
                err = max(err, abs(fc.evaluate(start + f) - v))
        pinned[f] = err
    specs.store(action, raw)
    # QC on what was written (stepped frames hold the last key).
    held, last = [], 0
    keyset = set(r['frames'])
    for f in range(n):
        if f in keyset:
            last = f
        held.append(channels.to_pose(r['rig'], r['values'][last]))
    report = qc.report(r['rig'], r['spec'], held, r['contact'], r['locks'], r['weight'], r['flight'],
                       r['misses'], {f: e for f, e in pinned.items() if f > 0}, start, r['extra'],
                       [b['f'] for b in r['beats'] if b['role'] == 'action'])
    report['action'] = action.name
    action[specs.QC_PROP] = json.dumps(report, separators=(',', ':'))
    context.view_layer.update()
    return report


def rebake(context, obj):
    raw = specs.stored(_active_action(obj))
    if raw is None:
        raise ValueError('The active action has no motion spec; generate one first')
    return bake(context, obj, raw)
