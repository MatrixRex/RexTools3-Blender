"""Overlap and follow-through: damped rotational springs on secondary chains, baked per frame.

Each bone chases its (delayed) animated rotation; root acceleration pushes it like inertia would
(arms drag on takeoff, float in the air, flop on landing). Parameters: stiffness 0-1 (1.5-7.5 Hz),
damp 0-1 (damping ratio), delay (frames per bone down the chain), inertia (force gain).
"""

import math

from mathutils import Vector

from .qmath import blend, qexp, qlog

SUBSTEPS = 4
MAX_ACCEL = 3.0 * 9.81   # m/s^2: clamp finite-difference spikes at contacts
MAX_OFFSET = 0.6          # radians of lag/overshoot a bone may get
FOLLOW = 0.25             # passive share of the parent's whip (muscles co-contract the rest)


def chains(rig, secondary):
    """[(roles, params)] for the chains in the spec that this rig has."""
    out = []
    for name, params in secondary.items():
        for chain in rig.ad.groups.get(name, (name,)):
            roles = [r for r in rig.ad.chains.get(chain, ()) if rig.has(r)]
            if roles:
                out.append((roles, params))
    return out


def root_accel(rig, dense, fps):
    """Root acceleration per frame in m/s^2, armature directions."""
    n = len(dense)
    pos = [p.off * rig.world_scale for p in dense]
    acc = []
    for f in range(n):
        a, b, c = pos[max(f - 1, 0)], pos[f], pos[min(f + 1, n - 1)]
        v = (a - 2.0 * b + c) * (fps * fps)
        if v.length > MAX_ACCEL:
            v *= MAX_ACCEL / v.length
        acc.append(v)
    return [sum(acc[max(0, f - 1):f + 2], Vector()) / len(acc[max(0, f - 1):f + 2]) for f in range(n)]


def _sample(series, t):
    t = max(0.0, min(t, len(series) - 1.0))
    i = int(math.floor(t))
    j = min(i + 1, len(series) - 1)
    return blend(series[i], series[j], t - i)


def springs(rig, dense, spec):
    secondary = spec.get('secondary') or {}
    if not secondary:
        return
    fps = spec['fps']
    h = 1.0 / (fps * SUBSTEPS)
    acc = root_accel(rig, dense, fps)
    frames = [rig.fk(p) for p in dense]
    for roles, prm in chains(rig, secondary):
        freq = 1.5 + 6.0 * max(0.0, min(1.0, prm['stiffness']))
        zeta = max(0.05, min(1.5, prm['damp']))
        k, c = (2.0 * math.pi * freq) ** 2, 2.0 * zeta * 2.0 * math.pi * freq
        for i, role in enumerate(roles):
            target = [p.rot[role].copy() for p in dense]
            delay = prm['delay'] * i * 0.5
            name = rig.map[role]
            length = rig.bone_len(role) * rig.world_scale
            alpha = _parent_accel(rig, frames, name, fps)
            # Simulate the bone's offset from its (delayed) animated rotation. It is pushed by the
            # parent's angular acceleration (the bone lags when its parent whips) and by root
            # inertia; the spring pulls it back. A driven bone's own swing never makes it lag.
            x, v = Vector(), Vector()
            out = [_sample(target, -delay)]
            for f in range(1, len(dense)):
                M = frames[f]
                qp = rig.parent_rot(M, role)
                d = rig.direction(M, role)
                force = d.cross(-acc[f]) * (1.5 / max(length, 1e-3) * prm.get('inertia', 1.0))
                push = qp.inverted() @ (force - alpha[f] * (FOLLOW * prm.get('inertia', 1.0)))
                for _ in range(SUBSTEPS):
                    v += (x * -k - v * c + push) * h
                    x += v * h
                    if x.length > MAX_OFFSET:
                        x *= MAX_OFFSET / x.length
                out.append((qexp(x) @ _sample(target, f - delay)).normalized())
            for f, q in enumerate(out):
                dense[f].rot[role] = q


def _parent_accel(rig, frames, name, fps):
    """World angular acceleration (rad/s^2) of ``name``'s parent per frame."""
    parent = rig.parent[name]
    n = len(frames)
    if parent is None:
        return [Vector()] * n
    rot = [M[parent].to_quaternion().normalized() for M in frames]
    w = [qlog(rot[min(f + 1, n - 1)] @ rot[max(f - 1, 0)].inverted()) * (fps / 2.0) for f in range(n)]
    acc = [(w[min(f + 1, n - 1)] - w[max(f - 1, 0)]) * (fps / 2.0) for f in range(n)]
    return [sum(acc[max(0, f - 1):f + 2], Vector()) / len(acc[max(0, f - 1):f + 2]) for f in range(n)]
