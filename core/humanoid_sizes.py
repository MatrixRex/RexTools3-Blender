"""Control sizes relative to the character, and which shape each role gets.

Sizes are fractions of the character height H (lowest to highest mapped bone, along world up,
in armature units), so controls stay visible on any rig scale. ``control_size`` scales all.
"""

from mathutils import Vector

from . import humanoid_fingers as hands

# role -> (shape key, size as a fraction of H: XZ radius for ring-like shapes, half-extent for IK)
BODY_STYLE = {
    'root': ('root', 0.226), 'pelvis': ('hips', 0.10), 'spine': ('hips', 0.085), 'chest': ('hips', 0.10),
    'neck': ('hips', 0.055), 'head': ('head', 0.219), 'shoulder_l': ('shoulder', 0.07),
    'shoulder_r': ('shoulder', 0.07),
}
# IK controls follow the part they move: half-extent = factor x (hand + fingers) or (foot + toes) length
IK_STYLE = {'arm': ('hand_ik', 0.93), 'leg': ('foot_ik', 0.91)}
IK_LIMITS = (0.04, 0.30)   # clamp as a fraction of the character height
POLE_STYLE = ('pole', 0.04)
TAPER_END = 0.55   # the top neck bone keeps this share of the hips size
RING_UPPER, RING_LOWER, RING_END, RING_OTHER = 0.06, 0.05, 0.05, 0.03


def up_vector(obj):
    """World up expressed in armature space."""
    return (obj.matrix_world.to_3x3().inverted_safe() @ Vector((0, 0, 1))).normalized()


def extent(obj, mapping):
    """(lowest, highest) point of the mapped skeleton along world up, in armature units."""
    up = up_vector(obj)
    points = [p.dot(up) for role, name in mapping.items() if name and role != 'root'
              for p in (obj.data.bones[name].head_local, obj.data.bones[name].tail_local)]
    return (min(points), max(points)) if points else (0.0, 1.0)


def character_height(obj, mapping):
    """Height of the mapped skeleton along world up, in armature units."""
    low, high = extent(obj, mapping)
    return max(high - low, 1e-4)


def extra_body_bones(obj, mapping):
    """Unmapped bones inside the spine and neck chains, as {bone name: style role}.

    Rigs often have more spine or neck bones than the mapped roles (Spine1, Neck2, ...). They
    get the same shape as the neighbouring mapped role instead of a plain ring.
    """
    bones, mapped = obj.data.bones, {v for v in mapping.values() if v}
    found = {}

    def walk(start, stop_names, role):
        path, bone = [], bones[start].parent if start in bones else None
        while bone is not None and bone.name not in stop_names:
            if bone.name not in mapped:
                path.append(bone.name)
            bone = bone.parent
        if bone is not None:             # reached the stop bone, so this really is the chain
            found.update({name: role for name in path})

    pelvis = mapping.get('pelvis')
    top = mapping.get('chest') or mapping.get('spine')
    if pelvis and top:
        walk(top, {pelvis}, 'spine')
    stops = {mapping[r] for r in ('neck', 'chest', 'spine', 'pelvis') if mapping.get(r)}
    if mapping.get('head') and stops:
        walk(mapping['head'], stops, 'neck')
    return found


def body_taper(obj, mapping):
    """{bone: size fraction} for the pelvis -> head chain, shrinking steadily from the hips.

    Every bone between the pelvis and the head (mapped or not) takes part. The last bone stays at
    TAPER_END of the hips size so the neck never becomes tiny. Empty if the chain is not a clean
    line from the head down to the pelvis.
    """
    pelvis, head = mapping.get('pelvis'), mapping.get('head')
    if not pelvis or not head or head not in obj.data.bones:
        return {}
    path, bone = [], obj.data.bones[head].parent
    while bone is not None and bone.name != pelvis:
        path.append(bone.name)
        bone = bone.parent
    if bone is None:
        return {}
    chain = [pelvis] + path[::-1]
    start = BODY_STYLE['pelvis'][1]
    end = start * TAPER_END
    last = max(len(chain) - 1, 1)
    return {name: start + (end - start) * i / last for i, name in enumerate(chain)}


def body_styles(obj, mapping):
    """{bone: (shape key, size fraction)} for root, pelvis, spine, neck, head and shoulders."""
    styles = {mapping[role]: style for role, style in BODY_STYLE.items() if mapping.get(role)}
    styles.update({name: BODY_STYLE[role] for name, role in extra_body_bones(obj, mapping).items()})
    styles.update({name: ('hips', fraction) for name, fraction in body_taper(obj, mapping).items()})
    return styles


def ground_offset(obj, mapping, end_name, shape_min_z, size, height):
    """Local Z shift that puts the bottom of an aligned foot shape just above the floor."""
    low, _ = extent(obj, mapping)
    ankle = obj.data.bones[end_name].head_local.dot(up_vector(obj))
    return -(ankle - low) - shape_min_z * size + height * 0.002


def end_reach(obj, mapping, key, chains=None):
    """Length of the hand (plus longest finger chain) or foot (plus toe chain) in armature units."""
    end = obj.data.bones[mapping[('hand_' if key.startswith('arm') else 'foot_') + key[-1]]]
    if chains:
        paths = [c['bones'] for c in chains]
    else:
        paths = [hands.chain_from(obj, c.name) for c in end.children if not hands._skipped(c.name)]
    extra = max((sum(obj.data.bones[n].length for n in path) for path in paths), default=0.0)
    return end.length + extra


def ik_size(obj, mapping, key, chains, height):
    shape, factor = IK_STYLE[key[:3]]
    low, high = IK_LIMITS
    return shape, min(max(factor * end_reach(obj, mapping, key, chains), low * height), high * height)


def limb_ring(role):
    """Ring size fraction for an FK limb bone role such as 'upper_arm_l' or 'foot_r'."""
    if role.startswith(('upper_arm', 'thigh')):
        return RING_UPPER
    if role.startswith(('forearm', 'shin')):
        return RING_LOWER
    return RING_END
