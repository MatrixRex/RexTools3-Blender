"""Numeric QC of a baked motion: compact JSON an LLM can read instead of screenshots.

Distances in cm, angles in degrees, frames on the timeline. ``issues`` lists only what needs a look.
"""

import math
import statistics

from mathutils import Vector

from . import stages


def _r(x, n=1):
    return round(float(x), n)


def _top(items, key, n=4):
    return sorted(items, key=key, reverse=True)[:n]


def _angle(a, b):
    return math.degrees(math.acos(max(-1.0, min(1.0, a.dot(b)))))


def report(rig, spec, dense, contact, locks, weight, flight, misses, pinned, start, extra, hits=()):
    fps, cm = spec['fps'], 100.0 * rig.world_scale
    frames = [rig.fk(p) for p in dense]
    issues = []
    out = {'frames': [start, start + len(dense) - 1], 'fps': fps}

    # Foot slide and penetration.
    lock_of = {}
    for first, last, feet in locks:
        for f in range(first, last + 1):
            lock_of[f] = feet
    slide, sink = [], []
    ground = {side: pos.dot(rig.up) for side, (pos, _) in locks[0][2].items()} if locks else {}
    for f, M in enumerate(frames):
        for side, legs in rig.ad.legs.items():
            p = rig.head(M, legs[2])
            if contact[f] and f in lock_of:
                pos, rot = lock_of[f][side]
                toe = pos + rot @ Vector((0.0, rig.bone_len(legs[2]), 0.0))
                d = min(rig.flat(p - pos).length, rig.flat(rig.tail(M, legs[2]) - toe).length) * cm
                slide.append((d, f, side))
            elif side in ground:
                depth = (ground[side] - p.dot(rig.up)) * cm
                if depth > 1.0:
                    sink.append((depth, f, side))
    max_slide = max((s[0] for s in slide), default=0.0)
    out['foot_slide_cm'] = _r(max_slide, 2)
    if max_slide > 1.0:
        worst = _top(slide, key=lambda s: s[0], n=3)
        issues.append('foot slide ' + ', '.join(f'{s[2]}@{start + s[1]}:{_r(s[0])}cm' for s in worst))
    if sink:
        worst = _top(sink, key=lambda s: s[0], n=3)
        issues.append('foot below ground ' + ', '.join(f'{s[2]}@{start + s[1]}:{_r(s[0])}cm' for s in worst))
    misses = {f: m for f, m in misses.items() if m * cm > 1.0}
    if misses:
        worst = _top(list(misses.items()), key=lambda kv: kv[1], n=3)
        issues.append('leg cannot reach ' + ', '.join(f'@{start + f}:{_r(m * cm)}cm' for f, m in worst))

    # Joint limits.
    limits = []
    for parent, child, maximum in rig.ad.hinges:
        if not (rig.has(parent) and rig.has(child)):
            continue
        for f, M in enumerate(frames):
            a = _angle(rig.direction(M, parent), rig.direction(M, child))
            if a > maximum:
                limits.append((a - maximum, f, child, _r(a)))
    for parent, child, maximum in rig.ad.cones:
        if not (rig.has(parent) and rig.has(child)):
            continue
        rest = _angle(rig.direction(frames[0], parent), rig.direction(frames[0], child))
        for f, M in enumerate(frames):
            a = abs(_angle(rig.direction(M, parent), rig.direction(M, child)) - rest)
            if a > maximum:
                limits.append((a - maximum, f, child, _r(a)))
    for parent, child, _ in rig.ad.hinges:   # knees must not bend backwards
        if child.startswith('shin') and rig.has(parent) and rig.has(child):
            for f, M in enumerate(frames):
                t, s = rig.direction(M, parent), rig.direction(M, child)
                knee_fwd = (t - s).dot(rig.fwd)
                if _angle(t, s) > 8.0 and knee_fwd < 0.0:
                    limits.append((_angle(t, s), f, child + ' reversed', _r(_angle(t, s))))
    out['joint_limit_violations'] = len(limits)
    if limits:
        issues.append('joint limits ' + ', '.join(f'{l[2]}@{start + l[1]}:{l[3]}deg' for l in _top(limits, key=lambda l: l[0])))

    # Velocity spikes (angular speed per bone, deg/frame).
    spikes = []
    legs = {r for chain in rig.ad.legs.values() for r in chain}
    impact = set()
    if flight:   # legs legitimately whip at takeoff and touchdown
        impact = {flight['takeoff'], flight['takeoff'] + 1, flight['land'] - 1, flight['land'], flight['land'] + 1}
    for role in rig.order_roles():
        n = rig.map[role]
        speeds = []
        for f in range(1, len(frames)):
            a = math.degrees(frames[f][n].to_quaternion().rotation_difference(frames[f - 1][n].to_quaternion()).angle)
            speeds.append(min(a, 360.0 - a))
        moving = [s for s in speeds if s > 0.05]
        if not moving:
            continue
        med = statistics.median(moving)
        limit = max(4.0 * med, 12.0 * 30.0 / fps)
        for f, s in enumerate(speeds, start=1):
            around = [speeds[j] for j in (f - 2, f) if 0 <= j < len(speeds)]
            sudden = s > 2.5 * (sum(around) / len(around)) if around else False   # a pop, not a fast move
            hit = any(abs(f - h) <= 1 for h in hits)   # intended stops on 'action' beats
            if s > limit and sudden and not hit and not (role in legs and f in impact):
                spikes.append((s / max(med, 1e-6), f, role, _r(s)))
    out['velocity_spikes'] = len(spikes)
    if spikes:
        issues.append('velocity spikes ' + ', '.join(f'{s[2]}@{start + s[1]}:{s[3]}deg/f' for s in _top(spikes, key=lambda s: s[0])))

    # Centre of mass over support, and flight consistency.
    off_support = []
    for f, M in enumerate(frames):
        near = flight and min(abs(f - flight['takeoff']), abs(f - flight['land'])) < 4
        if contact[f] and weight[f] >= 1.0 and not near:
            masses = rig.com_extra(dense[f], M) if getattr(rig, 'com_extra', None) else ()
            d = rig.flat(rig.com(M, masses) - stages.lock_support(rig, lock_of[f])).length * cm if f in lock_of else 0.0
            off_support.append((d, f))
    worst = max(off_support, default=(0.0, 0))
    out['com_offset_cm'] = _r(worst[0])
    foot = rig.bone_len(rig.ad.legs['l'][2]) * cm
    if worst[0] > max(8.0, 0.6 * foot):
        issues.append(f'COM off support @{start + worst[1]}:{_r(worst[0])}cm')
    if flight:
        g = stages.gravity(rig, spec) * rig.world_scale
        com_z = [rig.com(M).dot(rig.up) * rig.world_scale for M in frames]
        accel = [(com_z[f - 1] - 2 * com_z[f] + com_z[f + 1]) * fps * fps
                 for f in range(flight['takeoff'] + 2, flight['land'] - 1)]
        out['air'] = {'frames': flight['land'] - flight['takeoff'], 'apex_cm': _r(flight['apex'] * cm),
                      'launch_mps': _r(flight['v_launch'] * rig.world_scale, 2)}
        if accel:
            err = abs(statistics.mean(accel) + g) / g
            out['air']['gravity_error_pct'] = _r(100 * err)
            if err > 0.25:
                issues.append(f'COM fall rate off gravity by {_r(100 * err)}% (limbs moving a lot in air)')
        if flight['clamped']:
            issues.append('ballistic blend clamped on ' + '/'.join(flight['clamped']) +
                          ' (give push-off/absorb more frames or more distance)')

    # Locked frames.
    if pinned:
        out['locked'] = {str(start + f): _r(err, 6) for f, err in pinned.items()}
        bad = [f for f, err in pinned.items() if err > 1e-4]
        if bad:
            issues.append('locked frames changed: ' + ', '.join(str(start + f) for f in bad))
    out.update(extra)
    out['issues'] = issues
    out['ok'] = not issues
    return out
