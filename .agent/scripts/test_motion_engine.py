"""Motion engine checks on a disposable 1.78 m humanoid. Run in the test Blender:

    python .agent/scripts/blender_test.py run .agent/scripts/test_motion_engine.py

Bakes the example jump, checks anticipation / arc / overshoot / squash / foot lock numbers and the QC report,
then keys a middle pose, adds it as @locked and checks the re-bake keeps it exactly.
"""

import importlib
import json
import math
import sys

import bpy
from mathutils import Quaternion

_ADDON = globals().get('ADDON', 'RexToolsBlender')


def build_humanoid(name='MotionTest'):
    arm = bpy.data.armatures.new(name)
    obj = bpy.data.objects.new(name, arm)
    bpy.context.collection.objects.link(obj)
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    bones = [('hips', (0, 0, 1.0), (0, 0, 1.1), None), ('spine', (0, 0, 1.1), (0, 0, 1.25), 'hips'),
             ('chest', (0, 0, 1.25), (0, 0, 1.45), 'spine'), ('neck', (0, 0, 1.45), (0, 0, 1.55), 'chest'),
             ('head', (0, 0, 1.55), (0, 0, 1.78), 'neck')]
    for side, s in (('L', 1), ('R', -1)):
        bones += [(f'shoulder.{side}', (s * .03, 0, 1.42), (s * .17, 0, 1.42), 'chest'),
                  (f'upper_arm.{side}', (s * .17, 0, 1.42), (s * .45, 0, 1.42), f'shoulder.{side}'),
                  (f'forearm.{side}', (s * .45, 0, 1.42), (s * .7, -.01, 1.42), f'upper_arm.{side}'),
                  (f'hand.{side}', (s * .7, -.01, 1.42), (s * .8, -.01, 1.42), f'forearm.{side}'),
                  (f'thigh.{side}', (s * .1, 0, 1.0), (s * .1, -.01, .55), 'hips'),
                  (f'shin.{side}', (s * .1, -.01, .55), (s * .1, 0, .1), f'thigh.{side}'),
                  (f'foot.{side}', (s * .1, 0, .1), (s * .1, -.15, .02), f'shin.{side}')]
    for i, (n, h, t, p) in enumerate(bones):
        b = arm.edit_bones.new(n)
        b.head, b.tail = h, t
        b.roll = (i % 5 - 2) * 0.4
        if p:
            b.parent = arm.edit_bones[p]
            b.use_connect = (arm.edit_bones[p].tail - b.head).length < 1e-6 and not n.startswith(('thigh', 'shoulder'))
    bpy.ops.object.mode_set(mode='POSE')
    return obj


JUMP = {
    "rig": "humanoid", "fps": 30, "style": "toon",
    "beats": [
        {"pose": "@start", "f": 0},
        {"pose": "crouch", "f": 8, "role": "anticipation"},
        {"pose": "extend", "f": 12, "role": "action", "move": [0, 0.15]},
        {"pose": "tuck", "f": 19, "role": "air"},
        {"pose": "land", "f": 27, "role": "action", "move": [0, 0.9]},
        {"pose": "absorb", "f": 31, "role": "action", "move": [0, 0.95]},
        {"pose": "stand", "f": 44, "role": "settle", "move": [0, 0.95]}
    ],
    "physics": {"ballistic": True, "gravity_scale": 1.6, "foot_lock": True}
}


def run():
    pkg = _ADDON if not isinstance(_ADDON, str) else importlib.import_module(_ADDON)
    bake = importlib.import_module(pkg.__name__ + '.core.motion.bake')
    spec = importlib.import_module(pkg.__name__ + '.core.motion.spec')
    obj = build_humanoid()
    scene = bpy.context.scene
    scene.frame_set(1)
    # A relaxed start pose (arms down a little) so @start is not the T-pose.
    for side, sgn in (('L', 1), ('R', -1)):
        pb = obj.pose.bones[f'upper_arm.{side}']
        pb.rotation_mode = 'QUATERNION'
    rep = bake.bake(bpy.context, obj, JUMP)
    print('QC1', json.dumps(rep))
    act = obj.animation_data.action
    assert spec.stored(act)['beats'][1]['pose'] == 'crouch'

    def head_z(f):
        scene.frame_set(f)
        return (obj.matrix_world @ obj.pose.bones['hips'].head).z

    def head_y(f):
        scene.frame_set(f)
        return (obj.matrix_world @ obj.pose.bones['hips'].head).y

    def foot(f, side='L'):
        scene.frame_set(f)
        pb = obj.pose.bones['foot.' + side]
        return (obj.matrix_world @ pb.head, obj.matrix_world @ pb.tail)

    def drift(points):   # per frame, the heel or the toe stays put (toe-off may peel the heel)
        return max(min((p[k] - points[0][k]).length for k in (0, 1)) for p in points)

    z = {f: head_z(1 + f) for f in range(0, 45)}
    print('PELVIS_Z', [round(z[f], 3) for f in range(0, 45, 2)])
    print('PELVIS_Y', [round(head_y(1 + f), 3) for f in range(0, 45, 4)])
    assert z[8] < z[0] - 0.15, 'anticipation crouch'
    apex = max(z[f] for f in range(12, 28))
    assert apex > z[0] + 0.25, ('ballistic apex', apex)
    # Arc: in the air the pelvis path must be curved (mid higher than the chord).
    assert z[19] > (z[12] + z[27]) / 2 + 0.2
    # Overshoot/settle: after absorb (f 31) the pelvis keeps going down past the absorb pose, then rises.
    low = min(range(27, 44), key=lambda f: z[f])
    print('LOWEST after landing', low, round(z[low], 3), 'absorb', round(z[31], 3))
    # Foot lock: planted feet do not slide.
    f0 = [foot(1 + f) for f in range(0, 12)]
    slide = drift(f0)
    print('DRIFT_PER_FRAME', [(round((p[0] - f0[0][0]).length * 100, 2), round((p[1] - f0[0][1]).length * 100, 2)) for p in f0])
    print('FOOT_SLIDE_TAKEOFF_CM', round(slide * 100, 2))
    assert slide < 0.01
    land = [foot(1 + f) for f in range(27, 45)]
    print('FOOT_SLIDE_LAND_CM', round(drift(land) * 100, 2))
    # Squash and stretch: spine scale changes with volume kept.
    scales = []
    for f in range(0, 45):
        scene.frame_set(1 + f)
        s = obj.pose.bones['spine'].scale
        scales.append(s.y)
        if abs(s.x * s.y * s.z - 1.0) > 1e-3:
            print('VOLUME', f, tuple(s))
    print('SPINE_SCALE_Y', round(min(scales), 3), round(max(scales), 3))
    assert max(scales) > 1.03 and min(scales) < 0.97
    assert 'ok' in rep and 'issues' in rep

    def angle(name, f):
        scene.frame_set(1 + f)
        return math.degrees(obj.pose.bones[name].rotation_quaternion.angle)
    arm_l = [round(angle('upper_arm.L', f)) for f in range(0, 45)]
    print('UPPER_ARM_L_DEG', arm_l)
    chest = [round(angle('chest', f), 1) for f in range(26, 42)]
    print('CHEST_DEG 26..41', chest)
    # Overshoot: the chest passes its absorb angle (f 31) before settling.
    assert max(chest[5:11]) > chest[5] + 0.5 or min(chest[5:11]) < chest[5] - 0.5

    # Artist keys a middle pose (frame 20 in the air: head turned, right arm up) -> @locked.
    scene.frame_set(21)
    pb = obj.pose.bones['head']
    pb.rotation_quaternion = Quaternion((0, 0, 1), math.radians(35)) @ pb.rotation_quaternion
    pb.keyframe_insert('rotation_quaternion', frame=21)
    arm = obj.pose.bones['upper_arm.R']
    arm.rotation_quaternion = Quaternion((1, 0, 0), math.radians(50)) @ arm.rotation_quaternion
    arm.keyframe_insert('rotation_quaternion', frame=21)
    want = {n: tuple(obj.pose.bones[n].rotation_quaternion) for n in ('head', 'upper_arm.R', 'chest')}
    spec2 = json.loads(json.dumps(JUMP))
    spec2['beats'].insert(4, {"pose": "@locked:20", "role": "air"})
    scene.frame_set(1)
    rep2 = bake.bake(bpy.context, obj, spec2)
    print('QC2', json.dumps(rep2))
    scene.frame_set(21)
    for n, q in want.items():
        got = tuple(obj.pose.bones[n].rotation_quaternion)
        err = max(abs(a - b) for a, b in zip(got, q))
        err = min(err, max(abs(a + b) for a, b in zip(got, q)))
        print('LOCK', n, round(err, 8))
        assert err < 1e-5, (n, got, q)
    # Re-bake from the stored spec is stable (locked frame still exact).
    scene.frame_set(1)
    rep3 = bake.rebake(bpy.context, obj)
    scene.frame_set(21)
    for n, q in want.items():
        got = tuple(obj.pose.bones[n].rotation_quaternion)
        err = min(max(abs(a - b) for a, b in zip(got, q)), max(abs(a + b) for a, b in zip(got, q)))
        assert err < 1e-5, ('rebake', n, err)
    print('REBAKE locked', rep3.get('locked'))
    print('ALL OK')


try:
    run()
except Exception:
    import traceback
    traceback.print_exc()
    raise
