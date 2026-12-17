"""Toon pass: volume-preserving squash and stretch, and smear frames (exaggeration lives in poses.py)."""

import math

from mathutils import Vector



def _vol(s):
    """Bone-space scale stretching along the bone (Y) by ``s`` with constant volume."""
    side = 1.0 / math.sqrt(max(s, 1e-3))
    return Vector((side, s, side))


def squash_stretch(rig, dense, contact, fps, amount):
    """Stretch the torso with vertical speed, squash it on crouches and impacts. Returns scale per frame."""
    role = rig.ad.squash
    if amount <= 0.0 or not rig.has(role):
        return []
    up, n = rig.up, len(dense)
    z = [p.off.dot(up) * rig.world_scale for p in dense]
    leg = rig.leg_len * rig.world_scale
    raw = []
    for f in range(n):
        v = (z[min(f + 1, n - 1)] - z[max(f - 1, 0)]) * fps / 2.0
        a = (z[min(f + 1, n - 1)] - 2 * z[f] + z[max(f - 1, 0)]) * fps * fps
        stretch = min(abs(v) / 4.0, 1.0)
        impact = min(max(a, 0.0) / 30.0, 1.0) if contact[f] and v < 0.5 else 0.0
        crouch = min(max(z[0] - z[f], 0.0) / (0.35 * leg), 1.0) if contact[f] else 0.0
        raw.append(1.0 + amount * (stretch - impact - 0.5 * crouch))
    s = [sum(raw[max(0, f - 1):f + 2]) / len(raw[max(0, f - 1):f + 2]) for f in range(n)]
    s = [max(1.0 - amount, min(1.0 + amount, x)) for x in s]
    for f, pose in enumerate(dense):
        pose.scl[role] = _vol(s[f])
    return s


def smear(rig, dense, fps, count, threshold=3.0):
    """Stretch the limb on the ``count`` fastest frames of each hand/foot (m/s above ``threshold``)."""
    if count <= 0:
        return []
    frames = [rig.fk(p) for p in dense]
    picked = []
    for tip, bone in rig.ad.smear:
        if not (rig.has(tip) and rig.has(bone)):
            continue
        pos = [rig.head(M, tip) * rig.world_scale for M in frames]
        speed = [((pos[min(f + 1, len(pos) - 1)] - pos[max(f - 1, 0)]) * fps / 2.0).length for f in range(len(pos))]
        best = sorted(range(len(speed)), key=lambda f: -speed[f])[:count]
        for f in best:
            if speed[f] < threshold:
                continue
            s = 1.0 + min(0.35, 0.04 * (speed[f] - threshold + 1.0))
            dense[f].scl[bone] = _vol(s)
            picked.append({'bone': bone, 'f': f, 'stretch': round(s, 3)})
    return picked
