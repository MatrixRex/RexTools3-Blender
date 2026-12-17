"""Disposable-scene Blender regression checks; run with --background --factory-startup --python.

Exercises detection, minimal bones, rest/animation preservation, rolled chains,
snapping, both bake directions, keyed visibility, invalid inputs and rollback.
"""

import sys
import json
import traceback
from pathlib import Path
import bpy
from mathutils import Matrix

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT.parent))


def run():
    import RexToolsBlender as addon
    addon.register()
    from RexToolsBlender.core import humanoid_rig as rig
    from RexToolsBlender.core import humanoid_pose as pose
    from RexToolsBlender.core.humanoid_map import blend_key, TAG
    from RexToolsBlender.core.action_fcurves import list_fcurves, assigned_slot
    bpy.ops.object.select_all(action='DESELECT')
    arm = bpy.data.armatures.new('TestHumanoid')
    obj = bpy.data.objects.new('TestHumanoid', arm)
    bpy.context.collection.objects.link(obj)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    definitions = [
        ('hips', (0,0,2), (0,0,2.3), None),
        ('spine', (0,0,2.3), (0,0,2.7), 'hips'),
        ('spine.001', (0,0,2.7), (0,0,3), 'spine'),
        ('head', (0,0,3), (0,0,3.4), 'spine.001')]
    for side, sign in [('L', 1), ('R', -1)]:
        definitions += [
            ('upper_arm.'+side, (sign*.2,0,2.9), (sign*.8,-.12,2.8), 'spine.001'),
            ('forearm.'+side, (sign*.8,-.12,2.8), (sign*1.4,0,2.7), 'upper_arm.'+side),
            ('hand.'+side, (sign*1.4,0,2.7), (sign*1.6,0,2.7), 'forearm.'+side),
            ('thigh.'+side, (sign*.2,0,2), (sign*.2,-.12,1.1), 'hips'),
            ('shin.'+side, (sign*.2,-.12,1.1), (sign*.2,0,.2), 'thigh.'+side),
            ('foot.'+side, (sign*.2,0,.2), (sign*.2,-.3,.1), 'shin.'+side)]
    for i, (name, head, tail, parent) in enumerate(definitions):
        b = arm.edit_bones.new(name)
        b.head, b.tail = head, tail
        b.roll = (i % 5 - 2) * .42
        if parent:
            b.parent = arm.edit_bones[parent]
    bpy.ops.object.mode_set(mode='POSE')
    obj.rotation_euler.z = .3
    obj.scale = (1.5,)*3
    mapping = rig.detect_mapping(obj)
    print('MAP', mapping)
    check = rig.validate_mapping(obj, mapping)
    assert check['valid'], check
    rest = {b.name: (b.parent.name if b.parent else None, b.matrix_local.copy(), b.use_deform) for b in arm.bones}
    for f in (1, 6, 12):
        bpy.context.scene.frame_set(f)
        for pb in obj.pose.bones:
            pb.rotation_mode = 'XYZ'
            pb.rotation_euler = (.02 * f, .01 * f, -.012 * f)
            pb.keyframe_insert('rotation_euler', frame=f)
        obj.pose.bones['hips'].location = (f*.01, 0, .01*f)
        obj.pose.bones['hips'].keyframe_insert('location', frame=f)
    source = obj.animation_data.action
    original_keys = sum(len(fc.keyframe_points) for fc in list_fcurves(source, assigned_slot(obj.animation_data)))
    samples = {}
    for f in range(1,13):
        bpy.context.scene.frame_set(f)
        samples[f] = pose.capture(obj, list(rest))
    data = rig.build_rig(bpy.context, obj, mapping)
    print('BUILT', json.dumps(data))
    assert len(arm.bones) == len(rest) + 12
    assert obj.animation_data.action == source
    assert not rig.validate_mapping(obj, mapping)['valid']
    for name, (parent, matrix, deform) in rest.items():
        b = arm.bones[name]
        assert (b.parent.name if b.parent else None) == parent
        assert max(abs(x-y) for a,c in zip(matrix, b.matrix_local) for x,y in zip(a,c)) < 1e-6
        assert b.use_deform == deform
    for f in range(1,13):
        bpy.context.scene.frame_set(f)
        for n, m in samples[f].items():
            assert max(abs(x-y) for a,c in zip(m, obj.pose.bones[n].matrix) for x,y in zip(a,c)) < 1e-5
    print('FK PRESERVED')
    for key, limb in data['limbs'].items():
        assert all(not arm.bones[n].hide for n in limb['bones'])
        assert arm.bones[limb['target']].hide and arm.bones[limb['pole']].hide
        before = pose.capture(obj, limb['bones'])
        rig.snap(bpy.context, obj, 'IK', key)
        errors = [(n, (obj.pose.bones[n].matrix.translation-before[n].translation).length,
                   obj.pose.bones[n].matrix.to_quaternion().rotation_difference(before[n].to_quaternion()).angle)
                  for n in limb['bones']]
        print('SNAP', key, errors)
        assert max(e[1] for e in errors) < .002
        assert max(min(e[2], abs(6.283185307-e[2])) for e in errors) < .02
        assert all(arm.bones[n].hide for n in limb['bones'])
        assert not arm.bones[limb['target']].hide
        rig.snap(bpy.context, obj, 'FK', key)
        obj[blend_key(key)] = .5
        pose.update(bpy.context, obj)
        assert all(not arm.bones[n].hide for n in limb['bones'])
        assert not arm.bones[limb['pole']].hide
        obj[blend_key(key)] = 0.0
        pose.update(bpy.context, obj)
    result = rig.bake(bpy.context, obj, 'IK', 1, 12)
    print('BAKE IK', result)
    assert source.use_fake_user
    assert source != obj.animation_data.action
    assert original_keys == sum(len(fc.keyframe_points) for fc in list_fcurves(source, source.slots[0]))
    baked_ik = obj.animation_data.action
    result = rig.bake(bpy.context, obj, 'FK', 1, 12)
    print('BAKE FK', result)
    assert obj.animation_data.action != baked_ik
    # Playback must drive visibility without explicit API sync calls.
    for f in (1, 6, 12):
        bpy.context.scene.frame_set(f)
        for limb in data['limbs'].values():
            assert all(not arm.bones[n].hide for n in limb['bones'])
            assert arm.bones[limb['target']].hide
    # Agent-facing validation operator accepts a JSON bone map and returns structured status.
    status = bpy.ops.rextools3.humanoid_snap(mode='IK', limb='leg_l', keyframe=True)
    assert status == {'FINISHED'}
    bpy.context.scene.frame_set(12)
    assert obj[blend_key('leg_l')] == 1
    assert not arm.bones[data['limbs']['leg_l']['target']].hide
    # Live NLA should fail safely without replacing the assigned action.
    current = obj.animation_data.action
    track = obj.animation_data.nla_tracks.new()
    track.strips.new('NLA source', 1, source)
    try:
        rig.bake(bpy.context, obj, 'IK', 1,12)
        raise AssertionError('Expected NLA rejection')
    except ValueError as error:
        assert 'NLA' in str(error)
    assert obj.animation_data.action == current
    print('NLA GUARD PASSED')
    obj.animation_data.nla_tracks.remove(track)
    # Straight chains, nonstandard names, one-limb maps, and setup rollback.
    bpy.ops.object.mode_set(mode='OBJECT')
    obj.select_set(False)
    second_arm = bpy.data.armatures.new('Straight')
    second = bpy.data.objects.new('Straight', second_arm)
    bpy.context.collection.objects.link(second)
    second.select_set(True)
    bpy.context.view_layer.objects.active = second
    bpy.ops.object.mode_set(mode='EDIT')
    for name, head, tail, parent in [('body', (0,0,3), (0,0,4), None),
                                      ('skull', (0,0,4), (0,0,5), 'body'),
                                      ('a', (1,0,3), (1,0,2), 'body'),
                                      ('b', (1,0,2), (1,0,1), 'a'),
                                      ('c', (1,0,1), (1,-.3,1), 'b')]:
        bone = second_arm.edit_bones.new(name)
        bone.head, bone.tail = head, tail
        if parent:
            bone.parent = second_arm.edit_bones[parent]
    bpy.ops.object.mode_set(mode='OBJECT')
    explicit = {'pelvis': 'body', 'head': 'skull', 'thigh_l': 'a', 'shin_l': 'b', 'foot_l': 'c'}
    before_bones = list(second_arm.bones.keys())
    before_collections = list(second_arm.collections.keys())
    original_decorate = rig.decorate
    def failure(*args, **kwargs):
        raise RuntimeError('Injected setup failure')
    rig.decorate = failure
    try:
        rig.build_rig(bpy.context, second, explicit)
        raise AssertionError('Expected injected failure')
    except RuntimeError as error:
        assert 'Injected' in str(error)
    finally:
        rig.decorate = original_decorate
    assert list(second_arm.bones.keys()) == before_bones
    assert list(second_arm.collections.keys()) == before_collections
    assert TAG not in second
    assert second.mode == 'OBJECT'
    assert not rig.validate_mapping(second, dict(explicit, invalid_role='a'))['valid']
    assert not rig.validate_mapping(second, dict(explicit, shin_l='c', foot_l='b'))['valid']
    assert bpy.ops.rextools3.humanoid_build(mapping_json=json.dumps(explicit), validate_only=True) == {'FINISHED'}
    assert json.loads(second.rex_humanoid_settings.status)['valid']
    assert bpy.ops.rextools3.humanoid_build(mapping_json=json.dumps(explicit)) == {'FINISHED'}
    assert len(second_arm.bones) == len(before_bones) + 3
    straight_data = rig.info(second)
    straight_pose = pose.capture(second, ['a','b','c'])
    rig.snap(bpy.context, second, 'IK')
    # A straight limb gets a starting bend for IK; the solver then straightens it again to within
    # about 0.12% of the limb length (2.4 mm on this 2 m leg).
    assert 'bend' in straight_data['limbs']['leg_l']
    for name, expected in straight_pose.items():
        assert (second.pose.bones[name].matrix.translation - expected.translation).length < .003
    rig.snap(bpy.context, second, 'FK')
    # Bone visibility is restored by frame handlers after animated property changes.
    for f, blend in ((1, 0.0), (2, 1.0), (3, .5)):
        second[blend_key('leg_l')] = blend
        second.keyframe_insert(data_path='["' + blend_key('leg_l') + '"]', frame=f)
    for f, fk_hidden, ik_hidden in ((1, False, True), (2, True, False), (3, False, False)):
        bpy.context.scene.frame_set(f)
        print('KEYED VISIBILITY', f, second[blend_key('leg_l')], second_arm.bones['a'].hide,
              second_arm.bones[straight_data['limbs']['leg_l']['target']].hide)
        assert second_arm.bones['a'].hide == fk_hidden
        assert second_arm.bones[straight_data['limbs']['leg_l']['target']].hide == ik_hidden
    # A failed pose solve must restore the source action and remove failed output.
    rig.snap(bpy.context, second, 'FK')
    second.pose.bones['a'].scale.y = 1.4
    second.pose.bones['a'].keyframe_insert('scale', frame=1)
    second[blend_key('leg_l')] = 0.0
    second.keyframe_insert(data_path='["' + blend_key('leg_l') + '"]', frame=1)
    bpy.context.scene.frame_set(1)
    source_before = second.animation_data.action
    action_count = len(bpy.data.actions)
    original_fit = pose.fit_pole
    def unreachable(context, target_obj, key, limb, matrices, fast=False):
        original_fit(context, target_obj, key, limb, matrices, fast)
        target_obj.pose.bones[limb['target']].location.x += 100
        pose.update(context, target_obj)
    pose.fit_pole = unreachable
    try:
        rig.bake(bpy.context, second, 'IK', 1, 1)
        raise AssertionError('Expected failed solve rejection')
    except ValueError as error:
        assert 'Source restored' in str(error)
    finally:
        pose.fit_pole = original_fit
    assert second.animation_data.action == source_before
    assert len(bpy.data.actions) == action_count
    print('STRAIGHT CHAIN, JSON API, VISIBILITY, BUILD/BAKE ROLLBACK PASSED')
    # Exercise full unregister/re-register for property and handler cleanup.
    addon.unregister()
    addon.register()
    print('ALL CHECKS PASSED')


try:
    run()
except Exception:
    traceback.print_exc()
    sys.exit(1)
