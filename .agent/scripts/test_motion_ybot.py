"""Motion engine on a real Mixamo rig (Y Bot FBX, Y-up axes, 0.01 armature scale), with side-view screenshots.

    python .agent/scripts/blender_test.py run .agent/scripts/test_motion_ybot.py --timeout 400

Set REX_YBOT to another Mixamo FBX if this one moves. Screenshots: .agent/scratch/blender_jobs/ybot_<spec>_<frame>.png
"""

import importlib
import json
import math
import os
from pathlib import Path

import bpy
from mathutils import Euler, Quaternion, Vector

FBX = os.environ.get('REX_YBOT', r"E:\Nazmul\01 Thunders\Virtual Cop Unity\Assets\Arts\Animations\Common\Standing Idle.fbx")
_ADDON = globals().get('ADDON', 'RexToolsBlender')
pkg = _ADDON if not isinstance(_ADDON, str) else importlib.import_module(_ADDON)
bake = importlib.import_module(pkg.__name__ + '.core.motion.bake')
EXAMPLES = Path(pkg.__file__).parent / 'core' / 'motion' / 'examples'
SHOTS = {'jump': (1, 9, 13, 17, 20, 25, 28, 32, 38, 45), 'punch': (1, 9, 15, 18, 20, 23, 35),
         'idle_to_wave': (1, 11, 21, 28, 35, 49, 63)}
state = {}


def setup():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    bpy.ops.import_scene.fbx(filepath=FBX)
    arm = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
    if arm.animation_data:
        arm.animation_data.action = None
    for pb in arm.pose.bones:
        pb.matrix_basis.identity()
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode='POSE')
    return arm


def run_spec(arm, name, extra=None):
    arm.animation_data.action = None if arm.animation_data else None
    for pb in arm.pose.bones:
        pb.matrix_basis.identity()
    spec = json.loads((EXAMPLES / f'{name}.json').read_text())
    if extra:
        extra(spec)
    bpy.context.scene.frame_set(1)
    rep = bake.bake(bpy.context, arm, spec, name=f'YBot_{name}')
    print('QC', name, json.dumps(rep))
    return rep


def driver():
    arm = setup()
    print('ARMATURE', arm.name, 'scale', tuple(round(s, 4) for s in arm.scale), 'bones', len(arm.data.bones))
    scene = bpy.context.scene
    T.refresh()
    space = T.area.spaces.active
    space.shading.type = 'SOLID'
    space.overlay.show_overlays = True
    rv3d = T.rv3d
    rv3d.view_perspective = 'ORTHO'
    rv3d.view_rotation = Euler((math.pi / 2, 0, math.pi / 2)).to_quaternion()   # right side view
    for name in ('jump', 'punch', 'idle_to_wave'):
        run_spec(arm, name)
        rv3d.view_location = Vector((0, -0.5 if name == 'jump' else 0, 0.95))
        rv3d.view_distance = 3.2
        for f in SHOTS[name]:
            scene.frame_set(f)
            T.redraw()
            yield 0.05
            T.screenshot(f'ybot_{name}_{f:02d}')
    # Locked middle key on the real rig: artist turns the head at frame 20, re-bake keeps it.
    run_spec(arm, 'jump')
    scene.frame_set(23)
    head = next(pb for pb in arm.pose.bones if pb.name.endswith('Head'))
    head.rotation_mode = 'QUATERNION'
    head.rotation_quaternion = Quaternion((0, 1, 0), math.radians(40)) @ head.rotation_quaternion
    head.keyframe_insert('rotation_quaternion', frame=23)
    want = tuple(head.rotation_quaternion)
    spec = json.loads((EXAMPLES / 'jump.json').read_text())
    spec['beats'].insert(4, {"pose": "@locked:22", "role": "air"})
    scene.frame_set(1)
    rep = bake.bake(bpy.context, arm, spec)
    print('QC locked', json.dumps(rep))
    scene.frame_set(23)
    got = tuple(head.rotation_quaternion)
    err = min(max(abs(a - b) for a, b in zip(got, want)), max(abs(a + b) for a, b in zip(got, want)))
    print('LOCK ERR', err)
    assert err < 1e-5
    print('ALL OK')
