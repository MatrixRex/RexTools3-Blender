"""Fast vs legacy IK bake: same quality, timing. Run with --background --factory-startup --python."""
import sys, time, math
from pathlib import Path
import bpy
sys.path.insert(0, str(Path(__file__).resolve().parents[2].parent))
sys.path.insert(0, str(Path(__file__).parent))
from test_humanoid_fingers import make


def run():
    import RexToolsBlender as addon
    addon.register()
    from RexToolsBlender.core import humanoid_rig as rig
    obj = make('B', 5, 3, True)
    rig.build_rig(bpy.context, obj)
    for f in range(1, 31, 5):
        for n, axis, amp in (('upper_arm.L', 2, .5), ('forearm.L', 0, .6), ('upper_arm.R', 1, .4),
                             ('thigh.L', 0, .5), ('shin.R', 0, .6)):
            pb = obj.pose.bones[n]
            pb.rotation_mode = 'XYZ'
            pb.rotation_euler = [0, 0, 0]
            pb.rotation_euler[axis] = amp * math.sin(f * .3)
            pb.keyframe_insert('rotation_euler', frame=f)
    import bmesh
    me = bpy.data.meshes.new('Heavy')
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=7, radius=0.5)
    bm.to_mesh(me); bm.free()
    heavy = bpy.data.objects.new('Heavy', me)
    bpy.context.collection.objects.link(heavy)
    for g in ('hips', 'forearm.L', 'thigh.R'):
        heavy.vertex_groups.new(name=g).add(list(range(len(me.vertices))), 0.5, 'REPLACE')
    mod = heavy.modifiers.new('Armature', 'ARMATURE')
    mod.object = obj
    print('VERTS', len(me.vertices))
    from RexToolsBlender.core import humanoid_bake
    real = humanoid_bake._disable_skinning
    bpy.context.scene.frame_set(1)
    res = {}
    for label, fast, skin in (('legacy', False, 0), ('fast+skin', True, 0), ('fast', True, 1)):
        humanoid_bake._disable_skinning = real if skin else (lambda o: [])
        t = time.time()
        info = rig.bake(bpy.context, obj, 'IK', 1, 30, fast)
        res[label] = time.time() - t
        print('RESULT', label, round(res[label], 2), info['max_position_error'], mod.show_viewport)
        obj.animation_data.action = bpy.data.actions[info['source_action']]
    # Regression: baking again while the rig sits in IK must still sample the FK source motion.
    spread = lambda a: max(max(k.co[1] for k in fc.keyframe_points) - min(k.co[1] for k in fc.keyframe_points)
                           for fc in __import__('RexToolsBlender.core.action_fcurves', fromlist=['x']).list_fcurves(a, obj.animation_data.action_slot)
                           if 'REX_IK_arm_L' in fc.data_path or 'REX_IK_leg_l' in fc.data_path) if False else None
    from RexToolsBlender.core.action_fcurves import list_fcurves
    src = bpy.data.actions[info['source_action']]
    for round_ in (1, 2):
        obj.animation_data.action = src
        assert obj['rex_ik_arm_l'] in (0.0, 1.0)
        info = rig.bake(bpy.context, obj, 'IK', 1, 30, True)
        out = obj.animation_data.action
        moves = max(max(k.co[1] for k in fc.keyframe_points) - min(k.co[1] for k in fc.keyframe_points)
                    for fc in list_fcurves(out, obj.animation_data.action_slot)
                    if 'REX_IK_leg_l' in fc.data_path and fc.data_path.endswith('location'))
        print('IK TARGET MOVEMENT round', round_, 'blend', obj['rex_ik_arm_l'], round(moves, 3))
        assert moves > 0.05, 'IK targets stayed frozen'
    # Replace mode: same action name, no extra action, no source left behind, targets animated.
    obj.animation_data.action = src
    count = len(bpy.data.actions)
    name = src.name
    other = bpy.data.objects.new('Other', None)
    bpy.context.collection.objects.link(other)
    other.animation_data_create().action = src
    info = rig.bake(bpy.context, obj, 'IK', 1, 30, True, True)
    assert info['replaced'] and obj.animation_data.action.name == name, info
    assert len(bpy.data.actions) == count - 1 + 0 or len(bpy.data.actions) == count, (len(bpy.data.actions), count)
    assert other.animation_data.action == obj.animation_data.action, 'other users must follow the replacement'
    assert not [a for a in bpy.data.actions if a.name.startswith(name + '.')], [a.name for a in bpy.data.actions]
    print('REPLACE OK', [a.name for a in bpy.data.actions])
    print('SPEEDUP', {k: round(res['legacy'] / v, 1) for k, v in res.items()})


try:
    run()
except Exception:
    import traceback; traceback.print_exc(); sys.exit(1)
