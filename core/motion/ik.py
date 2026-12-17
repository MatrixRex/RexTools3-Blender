"""Foot lock: planted feet hold their spot through every contact interval (analytic two-bone IK).

Legs are solved straight into FK basis rotations, so the result works on rigs with or without IK controls.
"""

import math

from mathutils import Quaternion, Vector

from .poses import heading


def lock_targets(rig, beats, dense, contact):
    """[(first, last, {side: (position, rotation)})] for each run of planted frames.

    The first run keeps where the feet are at frame 0. Later runs (after a landing) put the feet
    where the body lands: the start stance, carried with the root and turned by the beat ``dir``.
    """
    runs, f, n = [], 0, len(dense)
    while f < n:
        if not contact[f]:
            f += 1
            continue
        g = f
        while g + 1 < n and contact[g + 1]:
            g += 1
        runs.append((f, g))
        f = g + 1
    M0 = rig.fk(dense[0])
    pelvis0 = rig.head(M0, rig.ad.root)
    base = {side: (rig.head(M0, legs[2]), rig.world_rot(M0, legs[2])) for side, legs in rig.ad.legs.items()}
    dir0 = beats[0]['dir']
    out = []
    for first, last in runs:
        if first == 0:
            out.append((first, last, base))
            continue
        turn_deg = _dir_at(beats, first) - dir0
        turn = heading(rig, turn_deg)
        q_turn = Quaternion(rig.up, math.radians(turn_deg))
        M = rig.fk(dense[first])
        pelvis = rig.head(M, rig.ad.root)
        feet = {}
        for side, (pos, rot) in base.items():
            rel = turn @ rig.flat(pos - pelvis0)
            feet[side] = (rig.flat(pelvis) + rel + rig.up * pos.dot(rig.up), q_turn @ rot)
        out.append((first, last, feet))
    return out


def _dir_at(beats, frame):
    d = beats[0]['dir']
    for b in beats:
        if b['f'] <= frame:
            d = b['dir']
    return d


def weights(n, contact, air, after=4, before=5):
    """IK weight per frame: 1 when planted, fading out after takeoff and back in before landing
    (a longer fade-in, so the feet reach for the ground)."""
    w = [1.0 if c else 0.0 for c in contact]
    if air:
        for f in range(n):
            if not contact[f]:
                a = max(0.0, 1.0 - (f - air['takeoff']) / (after + 1.0))
                b = max(0.0, 1.0 - (air['land'] - f) / (before + 1.0))
                w[f] = max(a * a * (3.0 - 2.0 * a), b * b * (3.0 - 2.0 * b))
    return w


def _swing(rig, M, role, q_old, target_dir):
    """New basis rotation for ``role`` turning its posed direction onto ``target_dir`` (armature)."""
    current = rig.direction(M, role)
    s = current.rotation_difference(target_dir.normalized())
    qp = rig.parent_rot(M, role)
    return (qp.inverted() @ s @ qp @ q_old).normalized()


def solve_leg(rig, pose, side, pos, rot, weight, toe=True):
    """Bend ``side``'s leg so the ankle reaches ``pos`` with the foot at world rotation ``rot``.

    Returns the leftover distance (armature units) when the target is out of reach.
    """
    if weight <= 0.0:
        return 0.0
    thigh, shin, foot = rig.ad.legs[side]
    M = rig.fk(pose)
    hip = rig.head(M, thigh)
    a, b = rig.bone_len(thigh), rig.bone_len(shin)
    if toe:
        pos, rot = toe_off(rig, foot, hip, pos, rot, (a + b) * 0.985)
    d = pos - hip
    dist = d.length
    miss = max(0.0, dist - (a + b))
    dist = max(soft_reach(dist, a + b), abs(a - b) + 1e-5)
    axis = d.normalized()
    knee_fk = rig.head(M, shin) - hip
    bend = knee_fk - axis * knee_fk.dot(axis)
    facing = rig.flat(rig.world_rot(M, rig.ad.root) @ rig.F[rig.ad.root].inverted() @ rig.fwd)
    if facing.length < 1e-6:
        facing = rig.fwd
    if bend.length < 0.02 * a or bend.dot(facing) < 0.0:   # knees bend forward, never backwards
        bend = facing - axis * facing.dot(axis)
    bend.normalize()
    cos_a = max(-1.0, min(1.0, (a * a + dist * dist - b * b) / (2.0 * a * dist)))
    knee = hip + axis * (a * cos_a) + bend * (a * math.sqrt(max(0.0, 1.0 - cos_a * cos_a)))
    ankle = hip + axis * dist
    old = {r: pose.rot.get(r, Quaternion()).copy() for r in (thigh, shin, foot)}
    pose.rot[thigh] = _swing(rig, M, thigh, old[thigh], knee - hip)
    M = rig.fk(pose)
    pose.rot[shin] = _swing(rig, M, shin, old[shin], ankle - rig.head(M, shin))
    M = rig.fk(pose)
    pose.rot[foot] = (rig.parent_rot(M, foot).inverted() @ rot).normalized()
    if weight < 1.0:
        for r in (thigh, shin, foot):
            pose.rot[r] = old[r].slerp(pose.rot[r], weight)
    return miss * weight


SOFT_FROM = 0.94   # share of the full leg where the extension starts to ease out (no knee pop)


def soft_reach(dist, full):
    """Soft IK: past SOFT_FROM of the chain the solved length approaches ``full`` asymptotically."""
    start = full * SOFT_FROM
    if dist <= start:
        return dist
    span = full - start
    return start + span * (1.0 - math.exp(-(dist - start) / span))


def toe_off(rig, foot, hip, pos, rot, reach, max_deg=70.0):
    """Peel the heel (rotate the foot about its toe) until the ankle comes within ``reach`` of the hip."""
    if (pos - hip).length <= reach:
        return pos, rot
    toe = pos + rot @ Vector((0.0, rig.bone_len(foot), 0.0))
    lever = pos - toe
    axis = rig.flat(toe - pos).cross(rig.up)
    if axis.length < 1e-9:
        return pos, rot
    axis.normalize()
    lo, hi = 0.0, math.radians(max_deg)

    def ankle(angle):
        return toe + Quaternion(axis, -angle) @ lever

    if (ankle(hi) - hip).length > reach:
        lo = hi
    else:
        for _ in range(20):
            mid = 0.5 * (lo + hi)
            if (ankle(mid) - hip).length > reach:
                lo = mid
            else:
                hi = mid
    angle = hi if lo < hi else lo
    return ankle(angle), (Quaternion(axis, -angle) @ rot).normalized()


def foot_lock(rig, dense, locks, weight, air=None):
    """Solve both legs on every frame with weight > 0. Returns {frame: leftover distance}.

    Heels may peel (toe-off) on the ground and at takeoff, not while reaching for a landing.
    """
    misses = {}
    by_frame = {}
    for first, last, feet in locks:
        for f in range(first, last + 1):
            by_frame[f] = feet
    for f, pose in enumerate(dense):
        feet = by_frame.get(f) or _nearest(locks, f)
        if feet is None or weight[f] <= 0.0:
            continue
        for side, (pos, rot) in feet.items():
            toe = air is None or f <= air['takeoff'] or f >= air['land']
            miss = solve_leg(rig, pose, side, pos, rot, weight[f], toe)
            if miss > 1e-4 and weight[f] >= 1.0:
                misses[f] = max(misses.get(f, 0.0), miss)
    return misses


def _nearest(locks, f):
    """Feet of the closest planted run (used while fading in/out of the air)."""
    best, feet = None, None
    for first, last, fs in locks:
        d = min(abs(f - first), abs(f - last))
        if best is None or d < best:
            best, feet = d, fs
    return feet


def clamp_hinges(rig, dense, skip=()):
    """Unfold elbows (non-leg hinges) that bend past their limit; returns the number of fixes."""
    legs = {r for chain in rig.ad.legs.values() for r in chain}
    fixes = 0
    for pose in dense:
        for parent, child, maximum in rig.ad.hinges:
            if child in legs or child in skip or not (rig.has(parent) and rig.has(child)):
                continue
            M = rig.fk(pose)
            a, b = rig.direction(M, parent), rig.direction(M, child)
            angle = math.degrees(a.angle(b, 0.0))
            if angle <= maximum:
                continue
            axis = b.cross(a)
            if axis.length < 1e-6:
                continue
            target = Quaternion(axis.normalized(), math.radians(angle - maximum + 1.0)) @ b
            pose.rot[child] = _swing(rig, M, child, pose.rot.get(child, Quaternion()), target)
            fixes += 1
    return fixes


# --- arms and hands ---------------------------------------------------------------------------

def solve_two(rig, pose, chain, target, pole_dir, end_dir=None):
    """Two-bone IK on ``chain`` (upper, lower, end roles) to put the end's head on ``target``, the
    middle joint bending towards ``pole_dir``; optionally point the end bone along ``end_dir``.
    Returns the distance left when out of reach."""
    upper, lower, end = chain
    M = rig.fk(pose)
    root = rig.head(M, upper)
    a, b = rig.bone_len(upper), rig.bone_len(lower)
    d = target - root
    miss = max(0.0, d.length - (a + b))
    dist = min(max(d.length, abs(a - b) + 1e-5), (a + b) * 0.9995)
    axis = d.normalized()
    bend = pole_dir - axis * pole_dir.dot(axis)
    if bend.length < 1e-6:
        bend = axis.orthogonal()
    bend.normalize()
    cos_a = max(-1.0, min(1.0, (a * a + dist * dist - b * b) / (2.0 * a * dist)))
    joint = root + axis * (a * cos_a) + bend * (a * math.sqrt(max(0.0, 1.0 - cos_a * cos_a)))
    tip = root + axis * dist
    pose.rot[upper] = _swing(rig, M, upper, pose.rot.get(upper, Quaternion()), joint - root)
    M = rig.fk(pose)
    pose.rot[lower] = _swing(rig, M, lower, pose.rot.get(lower, Quaternion()), tip - rig.head(M, lower))
    if end_dir is not None:
        M = rig.fk(pose)
        pose.rot[end] = _swing(rig, M, end, pose.rot.get(end, Quaternion()), end_dir)
    return miss


GRIP_AT = 0.55   # where along the hand the handle sits (share of the hand bone from the wrist)


def place_hand(rig, pose, side, grip, wrap, pole_dir):
    """Hand ``side`` closes around ``grip`` (handle axis ``wrap``): the hand runs across the handle,
    continuing the forearm as far as the handle allows. Returns (miss, grip error) in armature units."""
    upper, fore, hand = rig.ad.arms[side]
    M = rig.fk(pose)
    v = grip - rig.head(M, upper)
    d = v - wrap * v.dot(wrap)
    d = d.normalized() if d.length > 1e-6 else -rig.up
    h = rig.bone_len(hand)
    miss = 0.0
    for _ in range(3):
        miss = solve_two(rig, pose, (upper, fore, hand), grip - d * (h * GRIP_AT), pole_dir, d)
        M = rig.fk(pose)
        f = rig.direction(M, fore)
        f = f - wrap * f.dot(wrap)
        if f.length > 0.2:
            d = (d + f.normalized()).normalized()
    M = rig.fk(pose)
    at = rig.head(M, hand) + rig.direction(M, hand) * (h * GRIP_AT)
    return miss, (at - grip).length
