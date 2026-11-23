"""Sample first, then convert a copied action. Never overwrite source animation."""

import math
import bpy

from .humanoid_map import blend_key
from . import humanoid_pose as pose
from .action_fcurves import assigned_slot, matching_slot, list_fcurves


def action_range(context, obj):
    """(start, end) frames of the armature's active action, else the scene range."""
    action = obj.animation_data.action if obj.animation_data else None
    if action is not None:
        first, last = action.frame_range
        return int(math.floor(first)), int(math.ceil(last))
    return context.scene.frame_start, context.scene.frame_end


def _source_blends(obj, source, slot, limbs):
    """Blend value to sample each limb with, from what the source action actually animates.

    The visible pose only shows the source motion if the animated representation is active.
    An action that keys the FK bones but not the IK controls is invisible while the rig sits
    in IK (the IK pins the limb), so sampling must happen in FK, and the other way round.
    A keyed blend property already switches by itself and is left alone.
    """
    if source is None:
        return {}
    paths = {fc.data_path for fc in list_fcurves(source, slot)}
    forced = {}
    for key, limb in limbs.items():
        if '["' + blend_key(key) + '"]' in paths:
            continue
        ik = any(p.startswith(f'pose.bones["{name}"]') for p in paths
                 for name in (limb['target'], limb['pole']))
        fk = any(p.startswith(f'pose.bones["{name}"]') for p in paths for name in limb['bones'])
        if ik != fk:
            forced[key] = 1.0 if ik else 0.0
    return forced


def _disable_skinning(obj):
    """Switch off Armature modifiers driven by obj so each pose update skips mesh deformation.

    Bake results depend only on the armature, but every depsgraph update would re-skin every
    bound mesh (the dominant cost on real characters). Returns [(modifier, old_state)].
    """
    saved = []
    for other in bpy.data.objects:
        for mod in other.modifiers:
            if mod.type == 'ARMATURE' and mod.object == obj and mod.show_viewport:
                saved.append((mod, True))
                mod.show_viewport = False
    return saved


def bake_animation(context, obj, mode, start, end, fast=True, replace=False):
    """Fast mode also pauses mesh skinning for the duration of the bake (always restored)."""
    saved = _disable_skinning(obj) if fast else []
    try:
        return _bake(context, obj, mode, start, end, fast, replace)
    finally:
        for mod, state in saved:
            mod.show_viewport = state


def _bake(context, obj, mode, start, end, fast, replace=False):
    from .humanoid_rig import info
    if mode not in {'IK', 'FK'}:
        raise ValueError('mode must be IK or FK')
    if not isinstance(start, int) or not isinstance(end, int) or start > end:
        raise ValueError('Use an integer frame range with start <= end')
    if end - start > 100000:
        raise ValueError('Bake at most 100001 frames at a time')
    data = info(obj)
    limbs = data['limbs']
    anim = obj.animation_data_create()
    if anim.use_tweak_mode or any(not track.mute and any(not s.mute for s in track.strips)
                                  for track in anim.nla_tracks):
        raise ValueError('Bake requires an active action; mute NLA tracks and leave tweak mode first')
    scene = context.scene
    frame, subframe = scene.frame_current, scene.frame_subframe
    source, slot = anim.action, assigned_slot(anim)
    bases = {pb.name: pb.matrix_basis.copy() for pb in obj.pose.bones}
    blends = {key: obj[blend_key(key)] for key in limbs}
    names = [name for limb in limbs.values() for name in limb['bones']]
    output = None
    old_fake = source.use_fake_user if source else False
    try:
        # Complete source sampling BEFORE writing any keys or switches.
        for key, value in _source_blends(obj, source, slot, limbs).items():
            obj[blend_key(key)] = value
        pose.update(context, obj)
        samples = []
        for f in range(start, end + 1):
            scene.frame_set(f)
            samples.append((f, pose.capture(obj, names)))
        output = source.copy() if source else bpy.data.actions.new(obj.name + ' Animation')
        output.name = (source.name if source else obj.name) + ' Rex ' + mode
        anim.action = output
        copied_slot = matching_slot(output, slot)
        if copied_slot:
            anim.action_slot = copied_slot
        paths = {'["' + blend_key(key) + '"]' for key in limbs}
        all_names = names + [n for limb in limbs.values() for n in (limb['target'], limb['pole'])]
        for name in all_names:
            pb = obj.pose.bones[name]
            paths.update(pb.path_from_id(p) for p in ('location', 'rotation_quaternion',
                                                     'rotation_euler', 'rotation_axis_angle', 'scale'))
        for fc in list_fcurves(output, assigned_slot(anim)):
            if fc.data_path in paths:
                for index in range(len(fc.keyframe_points) - 1, -1, -1):
                    point = fc.keyframe_points[index]
                    if start <= point.co.x <= end:
                        fc.keyframe_points.remove(point, fast=True)
                fc.update()
        previous = {}
        for f, matrices in samples:
            scene.frame_set(f)
            for key, limb in limbs.items():
                obj[blend_key(key)] = 0.0
            pose.update(context, obj)
            for key, limb in limbs.items():
                pose.match_fk(context, obj, limb, matrices)
                pose.match_ik(context, obj, limb, matrices)
                if mode == 'IK':
                    pose.fit_pole(context, obj, key, limb, matrices, fast)
            for key in limbs:
                obj[blend_key(key)] = 1.0 if mode == 'IK' else 0.0
            pose.update(context, obj)
            for name in all_names:
                pb = obj.pose.bones[name]
                if pb.rotation_mode == 'QUATERNION':
                    q = pb.rotation_quaternion.copy()
                    if name in previous:
                        q.make_compatible(previous[name])
                    pb.rotation_quaternion = q
                    previous[name] = q.copy()
                elif pb.rotation_mode not in {'AXIS_ANGLE'}:
                    euler = pb.rotation_euler.copy()
                    if name in previous:
                        euler.make_compatible(previous[name])
                    pb.rotation_euler = euler
                    previous[name] = euler.copy()
            pose.key_pose(obj, all_names, f)
            for key in limbs:
                obj.keyframe_insert(data_path='["' + blend_key(key) + '"]', frame=f,
                                    group='Rex IK / FK')
        for fc in list_fcurves(output, assigned_slot(anim)):
            if fc.data_path in paths:
                for point in fc.keyframe_points:
                    if start <= point.co.x <= end:
                        point.interpolation = 'CONSTANT' if fc.data_path.startswith('["rex_ik_') else 'LINEAR'
                fc.update()
        # Check actual action playback, not just the transforms assigned above.
        max_position, max_angle = 0.0, 0.0
        for f, matrices in samples:
            scene.frame_set(f)
            for name, expected in matrices.items():
                actual = obj.pose.bones[name].matrix
                max_position = max(max_position, (actual.translation - expected.translation).length)
                angle = actual.to_quaternion().rotation_difference(expected.to_quaternion()).angle
                max_angle = max(max_angle, min(angle, abs(math.tau - angle)))
        tolerance = max(limb['distance'] for limb in limbs.values()) * 0.001
        if max_position > tolerance or max_angle > 0.02:
            raise ValueError(f'{mode} could not preserve the sampled pose (position {max_position:.6g}, '
                             f'rotation {math.degrees(max_angle):.3f} deg). Source restored; '
                             'check limb stretch, nonuniform scale or animated twist')
        replaced = bool(replace and source)
        source_name = source.name if source else None
        if replaced:
            # Verified copy takes over: same name, same users (other objects, NLA strips), same fake user.
            output.use_fake_user = old_fake
            source.user_remap(output)
            bpy.data.actions.remove(source)
            output.name = source_name
            anim.action = output
            new_slot = matching_slot(output, slot)
            if new_slot:
                anim.action_slot = new_slot
        elif source:
            source.use_fake_user = True
        scene.frame_set(frame, subframe=subframe)
        return {'action': output.name, 'source_action': None if replaced else source_name, 'replaced': replaced,
                'mode': mode, 'solver': 'fast' if fast else 'legacy', 'start': start, 'end': end,
                'max_position_error': max_position, 'max_angle_error': max_angle}
    except Exception:
        anim.action = source
        if slot:
            anim.action_slot = slot
        if source:
            source.use_fake_user = old_fake
        if output:
            bpy.data.actions.remove(output)
        for name, matrix in bases.items():
            obj.pose.bones[name].matrix_basis = matrix
        for key, value in blends.items():
            obj[blend_key(key)] = value
        scene.frame_set(frame, subframe=subframe)
        pose.update(context, obj)
        raise
