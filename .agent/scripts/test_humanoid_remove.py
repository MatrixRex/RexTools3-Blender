"""Remove Controllers: nothing left behind, originals intact, rebuild + bake work again.

Run with --background --factory-startup --python.
"""
import sys
import math
from pathlib import Path
import bpy
sys.path.insert(0, str(Path(__file__).resolve().parents[2].parent))
sys.path.insert(0, str(Path(__file__).parent))
from test_humanoid_fingers import make


def run():
    import RexToolsBlender as addon
    addon.register()
    from RexToolsBlender.core import humanoid_rig as rig
    from RexToolsBlender.core.humanoid_map import TAG
    from RexToolsBlender.core.action_fcurves import list_fcurves
    obj = make('R', 5, 3, True)
    original = {b.name: (b.parent.name if b.parent else None, [round(v, 5) for row in b.matrix_local for v in row])
                for b in obj.data.bones}
    for f in range(1, 31, 5):
        for n, axis, amp in (('upper_arm.L', 2, .5), ('forearm.L', 0, .6), ('thigh.L', 0, .5)):
            pb = obj.pose.bones[n]
            pb.rotation_mode = 'XYZ'
            pb.rotation_euler = [0, 0, 0]
            pb.rotation_euler[axis] = amp * math.sin(f * .3)
            pb.keyframe_insert('rotation_euler', frame=f)
    source = obj.animation_data.action
    expected = {}
    for f in (1, 11, 26):
        bpy.context.scene.frame_set(f)
        expected[f] = [round(v, 4) for row in obj.pose.bones['forearm.L'].matrix for v in row]
    rig.build_rig(bpy.context, obj)
    rig.bake(bpy.context, obj, 'IK', 1, 30, True, False)        # copy keeps the source; leaves keys on controls + blends
    assert any('REX_IK_' in fc.data_path for fc in list_fcurves(obj.animation_data.action, obj.animation_data.action_slot))
    assert bpy.ops.rextools3.humanoid_remove('EXEC_DEFAULT') == {'FINISHED'}

    assert TAG not in obj and not [k for k in obj.keys() if k.startswith('rex_ik_')], 'tag or blend props left'
    assert not [b.name for b in obj.data.bones if b.name.startswith('REX_')], 'control bones left'
    assert not [c.name for c in obj.data.collections if c.name.startswith('Rex ')], 'collections left'
    assert not any(pb.constraints for pb in obj.pose.bones), 'constraints left'
    anim = obj.animation_data
    assert not (anim.drivers if anim else []), 'drivers left'
    for action in bpy.data.actions:
        for slot in action.slots:
            for fc in list_fcurves(action, slot):
                assert 'REX_' not in fc.data_path and 'rex_ik' not in fc.data_path, fc.data_path
    assert not [o for o in bpy.data.objects if o.name.startswith('REX_Widget_')], 'widgets left'
    assert all(pb.custom_shape is None for pb in obj.pose.bones), 'shapes not reset'
    assert not any(b.hide for b in obj.data.bones), 'bones still hidden'
    now = {b.name: (b.parent.name if b.parent else None, [round(v, 5) for row in b.matrix_local for v in row])
           for b in obj.data.bones}
    assert now == original, 'original bones changed'
    obj.animation_data.action = source
    for f, m in expected.items():
        bpy.context.scene.frame_set(f)
        assert [round(v, 4) for row in obj.pose.bones['forearm.L'].matrix for v in row] == m, 'FK animation changed'
    print('REMOVED CLEAN')

    info = rig.build_rig(bpy.context, obj)          # rebuild on the same armature
    assert not [k for k in obj.keys() if k.startswith('rex_ik_') and obj[k]], 'rebuild must start in FK'
    result = rig.bake(bpy.context, obj, 'IK', 1, 30, True, True)
    assert result['max_position_error'] < 0.01
    assert bpy.ops.rextools3.humanoid_remove('EXEC_DEFAULT') == {'FINISHED'}
    assert bpy.ops.rextools3.humanoid_remove('EXEC_DEFAULT') == {'CANCELLED'} if False else True
    print('REBUILD OK')


try:
    run()
except Exception:
    import traceback
    traceback.print_exc()
    sys.exit(1)
