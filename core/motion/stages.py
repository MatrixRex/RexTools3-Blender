"""Solver stages that work on beats and the dense per-frame pose list. Each stage is a plain function.

Frames are relative to the spec's ``start``; ``dense[i]`` is the Pose at frame i.
"""

import math

from mathutils import Vector

from . import ease
from .qmath import blend, qexp, qlog

G = 9.81


def gravity(rig, spec):
    """Gravity in armature units / s^2."""
    return G * float(spec['physics'].get('gravity_scale', 1.0)) / rig.world_scale


# --- timing -----------------------------------------------------------------------------------

def timing(spec, rig, warnings):
    """(beats, air) with frames resolved. ``air`` = {takeoff, land, i_take, i_land} or None.

    Air beats sit between a takeoff beat (the last ground beat) and a landing beat. With
    physics.height the airtime follows from gravity and later beats move with the landing.
    """
    beats = [dict(b) for b in spec['beats']]
    air_ix = [i for i, b in enumerate(beats) if b['role'] == 'air']
    if not air_ix or not spec['physics'].get('ballistic', True):
        return beats, None
    i_take, i_land = air_ix[0] - 1, air_ix[-1] + 1
    if i_take < 0 or i_land >= len(beats) or any(b['role'] != 'air' for b in beats[i_take + 1:i_land]):
        raise ValueError('air beats must be one run between a takeoff beat and a landing beat')
    height = spec['physics'].get('height')
    if height:
        g = G * float(spec['physics'].get('gravity_scale', 1.0))
        frames = max(2, round(math.sqrt(8.0 * float(height) / g) * spec['fps']))
        t0, old = beats[i_take]['f'] + beats[i_take]['hold'], beats[i_land]['f']
        delta = t0 + frames - old
        if delta and any(b['pose'].startswith('@locked') for b in beats[i_take + 1:]):
            warnings.append('physics.height ignored: a locked beat comes after takeoff')
        elif delta:
            for b in beats[i_take + 1:i_land]:
                b['f'] = t0 + round((b['f'] - t0) * frames / max(old - t0, 1))
            for b in beats[i_land:]:
                b['f'] += delta
    take = beats[i_take]['f'] + beats[i_take]['hold']
    return beats, {'takeoff': take, 'land': beats[i_land]['f'], 'i_take': i_take, 'i_land': i_land}


def length(beats):
    return beats[-1]['f'] + beats[-1]['hold'] + 1


# --- spacing and arcs ---------------------------------------------------------------------------

def mix(a, b, t):
    out = a.copy()
    for role in set(a.rot) | set(b.rot):
        if role in a.rot and role in b.rot:
            out.rot[role] = blend(a.rot[role], b.rot[role], t)
        elif role in b.rot:
            out.rot[role] = b.rot[role].copy()
    out.off = a.off.lerp(b.off, t)
    for role in set(a.loc) | set(b.loc):
        out.loc[role] = a.loc.get(role, Vector()).lerp(b.loc.get(role, Vector()), t)
    one = Vector((1.0, 1.0, 1.0))
    for role in set(a.scl) | set(b.scl):
        out.scl[role] = a.scl.get(role, one).lerp(b.scl.get(role, one), t)
    for key in set(a.aux) & set(b.aux):
        (la, qa), (lb, qb) = a.aux[key], b.aux[key]
        out.aux[key] = (la.lerp(lb, t), blend(qa, qb, t))
    return out


MOVING_HOLD = 0.06   # share of the way to the next pose a hold drifts, so holds never go dead


def spacing(rig, beats, poses, arc=0.15):
    """Dense poses. Each segment uses the *arriving* beat's ease; travel gets an upward root arc."""
    n = length(beats)
    dense = [None] * n
    for i, b in enumerate(beats):
        nxt = poses[i + 1] if i + 1 < len(poses) else None
        hold_end = b['f'] + b['hold']
        for f in range(b['f'], min(hold_end, n - 1) + 1):
            u = (f - b['f']) / b['hold'] if b['hold'] else 0.0
            dense[f] = mix(poses[i], nxt, MOVING_HOLD * u) if nxt is not None else poses[i].copy()
        if nxt is None:
            for f in range(hold_end + 1, n):
                dense[f] = poses[i].copy()
            continue
        a = mix(poses[i], nxt, MOVING_HOLD) if b['hold'] else poses[i]
        c = beats[i + 1]
        span = c['f'] - hold_end
        travel = rig.flat(nxt.off - a.off).length
        for f in range(hold_end + 1, c['f']):
            u = (f - hold_end) / span
            s = ease.ease(c['ease'], u, max(c['amount'], 0.2))
            p = mix(a, nxt, s)
            p.off += rig.up * (arc * travel * 4.0 * s * (1.0 - s))
            dense[f] = p
    return dense


# --- overshoot and settle -------------------------------------------------------------------------

def overshoot(rig, beats, poses, dense, amount, skip_root=(), skip=()):
    """After a beat reached at speed, keep going past it and settle (damped spring response).

    The response starts with the arrival velocity, so position and speed stay continuous.
    """
    if amount <= 0.0:
        return
    zeta, period = 0.35, 8.0
    wd = 2.0 * math.pi / period
    wn = wd / math.sqrt(1.0 - zeta * zeta)
    for i in range(1, len(beats)):
        c, b = beats[i], beats[i - 1]
        if not (ease.arrives_fast(c['ease']) or c['role'] in ('action', 'settle')) or c['role'] == 'air' or i in skip:
            continue
        span = c['f'] - (b['f'] + b['hold'])
        if span <= 0:
            continue
        speed = (ease.ease(c['ease'], 1.0) - ease.ease(c['ease'], 1.0 - 1e-3, max(c['amount'], 0.2))) / 1e-3 / span
        if c['ease'] == 'overshoot':
            speed = 0.6 / span   # the ease already overshot; just add a soft settle
        window = (beats[i + 1]['f'] if i + 1 < len(beats) else len(dense) - 1) - c['f']
        window = min(window, 14)
        if window < 3:
            continue
        a, p = poses[i - 1], poses[i]
        deltas = {r: qlog(a.rot[r].inverted() @ q) for r, q in p.rot.items() if r in a.rot}
        doff = p.off - a.off if i not in skip_root else p.off * 0.0
        for k in range(1, window + 1):
            f = c['f'] + k
            if f >= len(dense):
                break
            x = amount * speed * math.exp(-zeta * wn * k) * math.sin(wd * k) / wd
            x *= 0.5 * (1.0 + math.cos(math.pi * k / window))
            pose = dense[f]
            for r, d in deltas.items():
                pose.rot[r] = pose.rot[r] @ qexp(d * x)
            pose.off += doff * x


# --- contacts, ballistic flight, balance --------------------------------------------------------------

def contacts(n, air):
    """Per frame: True when the feet are planted."""
    if not air:
        return [True] * n
    return [not (air['takeoff'] < f < air['land']) for f in range(n)]


def _hermite(p0, m0, p1, m1, u):
    u2, u3 = u * u, u * u * u
    return p0 * (2 * u3 - 3 * u2 + 1) + m0 * (u3 - 2 * u2 + u) + p1 * (-2 * u3 + 3 * u2) + m1 * (u3 - u2)


def ballistic(rig, spec, beats, air, dense):
    """Root flies on a parabola between takeoff and landing; push-off and impact blend into it.

    Returns flight info (armature units) for QC.
    """
    if not air:
        return None
    fps = spec['fps']
    t0, t1 = air['takeoff'], air['land']
    ts = (t1 - t0) / fps
    g = gravity(rig, spec)
    p0, p1 = dense[t0].off.copy(), dense[t1].off.copy()
    up = rig.up
    vh = rig.flat(p1 - p0) / ts
    v0 = (p1 - p0).dot(up) / ts + 0.5 * g * ts

    def at(tau):
        return p0 + vh * tau + up * (v0 * tau - 0.5 * g * tau * tau)

    for f in range(t0, t1 + 1):
        dense[f].off = at((f - t0) / fps)
    launch = vh + up * v0
    land = vh + up * (v0 - g * ts)
    info = {'takeoff': t0, 'land': t1, 'v_launch': launch.length, 'apex': g * ts * ts / 8.0, 'clamped': []}
    # Push-off: from the beat before takeoff (at rest) to the launch velocity.
    i = air['i_take'] - 1
    if i >= 0:
        a = beats[i]['f'] + beats[i]['hold']
        _blend_segment(dense, a, t0, None, launch, fps, info, 'push')
    # Impact: from the landing velocity down into the next beat (at rest).
    if air['i_land'] + 1 < len(beats):
        _blend_segment(dense, t1, beats[air['i_land'] + 1]['f'], land, None, fps, info, 'absorb')
    return info


def _blend_segment(dense, a, b, v_start, v_end, fps, info, name):
    span = b - a
    if span < 1:
        return
    pa, pb = dense[a].off.copy(), dense[b].off.copy()
    dist = (pb - pa).length
    cap = 3.0 * dist   # a cubic with this tangent never moves backwards first
    m0 = (v_start * (span / fps)) if v_start is not None else pa * 0.0
    m1 = (v_end * (span / fps)) if v_end is not None else pa * 0.0
    for m in (m0, m1):
        if m.length > cap > 0.0:
            info['clamped'].append(name)
            m *= cap / m.length
    for f in range(a + 1, b):
        dense[f].off = _hermite(pa, m0, pb, m1, (f - a) / span)


def com_flight(rig, spec, air, dense, iterations=2):
    """In the air, move the root so the centre of mass - not the pelvis - follows the parabola."""
    if not air:
        return
    fps, t0, t1 = spec['fps'], air['takeoff'], air['land']
    ts, g, up = (t1 - t0) / fps, gravity(rig, spec), rig.up
    c0, c1 = rig.com(rig.fk(dense[t0])), rig.com(rig.fk(dense[t1]))
    vh = rig.flat(c1 - c0) / ts
    v0 = (c1 - c0).dot(up) / ts + 0.5 * g * ts
    for f in range(t0 + 1, t1):
        tau = (f - t0) / fps
        want = c0 + vh * tau + up * (v0 * tau - 0.5 * g * tau * tau)
        for _ in range(iterations):
            dense[f].off += want - rig.com(rig.fk(dense[f]))


def lock_support(rig, feet):
    """Support point of locked feet ({side: (position, rotation)}), pulled towards the weight-bearing
    foot when the rig has a ``support_bias`` (side, share)."""
    pts = {}
    for side, (pos, rot) in feet.items():
        foot = rig.ad.legs[side][2]
        toe = rot @ Vector((0.0, rig.bone_len(foot), 0.0))
        pts[side] = pos + rig.flat(toe) * 0.35
    mid = sum(pts.values(), Vector()) / len(pts)
    bias = getattr(rig, 'support_bias', None)
    if bias and bias[0] in pts:
        return mid.lerp(pts[bias[0]], bias[1])
    return mid


def balance(rig, dense, contact, air, amount, locks, extra=None):
    """Slide the root so the centre of mass sits over the planted feet (beyond a small tolerance)."""
    if amount <= 0.0 or not locks:
        return
    tol = 0.04 / rig.world_scale
    feet_at = {}
    for first, last, feet in locks:
        for f in range(first, last + 1):
            feet_at[f] = feet
    shifts = []
    for f, pose in enumerate(dense):
        w = 0.0
        if contact[f]:
            w = 1.0
            if air:
                w = min(1.0, min(abs(f - air['takeoff']), abs(f - air['land'])) / 4.0)
        if w <= 0.0 or f not in feet_at:
            shifts.append(Vector())
            continue
        M = rig.fk(pose)
        c = rig.flat(rig.com(M, extra(pose, M) if extra else ()) - lock_support(rig, feet_at[f]))
        excess = max(0.0, c.length - tol)
        shifts.append(-c.normalized() * excess * amount * w if c.length > 1e-9 else Vector())
    for f, pose in enumerate(dense):   # 5-tap smoothing so the shift never jitters
        win = shifts[max(0, f - 2):f + 3]
        pose.off += sum(win, Vector()) / len(win)


# --- pinned frames ----------------------------------------------------------------------------------

PIN_WINDOW = 8


def pin_window(beats, f, n, width=PIN_WINDOW):
    """(left, right) frames a correction at ``f`` may spread, stopping short of the neighbouring beats."""
    frames = sorted({b['f'] for b in beats})
    before = max([x for x in frames if x < f], default=None)
    after = min([x for x in frames if x > f], default=None)
    left = min(width, f - before) if before is not None else min(width, f)
    right = min(width, after - f) if after is not None else min(width, n - 1 - f)
    return left, right


def pin_weight(k, left, right):
    if k == 0:
        return 1.0
    span = left if k < 0 else right
    return 0.5 * (1.0 + math.cos(math.pi * abs(k) / span))


def pin_poses(dense, pins, beats):
    """Pull the frames around each pinned frame onto its captured pose (before the last foot lock,
    so planted feet are re-solved around the pin)."""
    n = len(dense)
    for f, pose in pins.items():
        left, right = pin_window(beats, f, n)
        for k in range(-max(left - 1, 0), right):
            if 0 <= f + k < n:
                dense[f + k] = mix(dense[f + k], pose, pin_weight(k, left, right))
