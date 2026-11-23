"""Hand/finger curl controller checks; run with --background --factory-startup --python."""

import sys
import math
from pathlib import Path
import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT.parent))


def make(name, fingers_per_hand, bones_per_finger, thumb=True):
    arm = bpy.data.armatures.new(name)
    obj = bpy.data.objects.new(name, arm)
    bpy.context.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    E = arm.edit_bones

    def bone(n, h, t, parent=None):
        b = E.new(n)
        b.head, b.tail = h, t
        if parent:
            b.parent = E[parent]
    bone('hips', (0, 0, 2), (0, 0, 2.3))
    bone('spine', (0, 0, 2.3), (0, 0, 2.7), 'hips')
    bone('head', (0, 0, 2.7), (0, 0, 3.1), 'spine')
    for side, sg in (('L', 1), ('R', -1)):
        bone('upper_arm.' + side, (sg * .2, 0, 2.6), (sg * .8, -.1, 2.6), 'spine')
        bone('forearm.' + side, (sg * .8, -.1, 2.6), (sg * 1.4, 0, 2.6), 'upper_arm.' + side)
        bone('hand.' + side, (sg * 1.4, 0, 2.6), (sg * 1.6, 0, 2.6), 'forearm.' + side)
        names = ['thumb'] * thumb + ['index', 'middle', 'ring', 'pinky'][:fingers_per_hand - thumb]
        for i, f in enumerate(names):
            y = 0.06 - 0.04 * i
            if f == 'thumb':
                y, ang = -0.07, 0
            seg = 0.2 / bones_per_finger
            parent = 'hand.' + side
            for j in range(bones_per_finger):
                n = f'{f}_{j}.{side}'
                x0 = 1.6 + j * seg
                bone(n, (sg * x0, y, 2.6), (sg * (x0 + seg), y, 2.6), parent)
                parent = n
    for side, sg in (('L', 1), ('R', -1)):
        for part, h, t, p in (('thigh', (sg * .2, 0, 2), (sg * .2, -.1, 1.1), 'hips'),
                              ('shin', (sg * .2, -.1, 1.1), (sg * .2, 0, .2), 'thigh.' + side),
                              ('foot', (sg * .2, 0, .2), (sg * .2, -.3, .1), 'shin.' + side)):
            bone(part + '.' + side, h, t, p)
            if part != 'thigh':
                E[part + '.' + side].parent = E[p]
    bpy.ops.object.mode_set(mode='POSE')
    return obj


def tip(obj, name):
    pb = obj.pose.bones[name]
    return (obj.matrix_world @ pb.tail).copy()


def run():
    import RexToolsBlender as addon
    addon.register()
    from RexToolsBlender.core import humanoid_rig as rig
    from RexToolsBlender.core import humanoid_fingers as hands
    for label, n_fingers, n_bones, thumb in (('full', 5, 3, True), ('proxy', 5, 1, True),
                                               ('three', 3, 2, False), ('mitten', 1, 1, False)):
        obj = make('H_' + label, n_fingers, n_bones, thumb)
        mapping = rig.detect_mapping(obj)
        found = hands.detect_fingers(obj, mapping)
        print(label, 'detected', {k: [(e['root'], e['thumb']) for e in v] for k, v in found.items()})
        before = {b.name: b.matrix_local.copy() for b in obj.data.bones}
        info = rig.build_rig(bpy.context, obj, mapping)
        for lk in ('arm_l', 'arm_r', 'leg_l', 'leg_r'):
            hb = obj.data.bones[info['limbs'][lk]['helper']]
            assert hb.hide and not any(c.is_visible for c in hb.collections) and hb.collections, 'helper must be hidden'
        obj.rotation_euler.z = .3      # aligned controls use the world floor, not armature axes
        bpy.context.view_layer.update()
        for lk in ('leg_l', 'leg_r', 'arm_l', 'arm_r'):
            m = obj.matrix_world.to_3x3() @ obj.data.bones[info['limbs'][lk]['target']].matrix_local.to_3x3()
            assert m.col[2].normalized().z > .99, (lk, 'Z should point up', m.col[2])
            if lk.startswith('leg'):
                assert abs(m.col[1].z) < 1e-4, (lk, 'foot control must lie flat', m.col[1])
        from RexToolsBlender.core import humanoid_sizes as hs
        mapped = {k: v for k, v in mapping.items() if v and k != 'root'}
        floor = min((obj.matrix_world @ p).z for n in mapped.values()
                    for p in (obj.data.bones[n].head_local, obj.data.bones[n].tail_local))
        for lk in ('leg_l', 'leg_r'):
            pb = obj.pose.bones[info['limbs'][lk]['target']]
            sc, tr = pb.custom_shape_scale_xyz, pb.custom_shape_translation
            R = obj.matrix_world.to_3x3() @ pb.matrix.to_3x3()
            base = obj.matrix_world @ pb.head
            zs = [(base + R @ (Vector((v.co.x * sc[0], v.co.y * sc[1], v.co.z * sc[2])) + tr)).z
                  for v in pb.custom_shape.data.vertices]
            print('FOOT SHAPE bottom', round(min(zs) - floor, 4), 'floor', round(floor, 3))
            assert 0 <= min(zs) - floor < 0.05, 'foot shape must sit on the floor'
        for limb in ('arm_l', 'arm_r'):
            fin = info['limbs'][limb]['fingers']
            ctrl = obj.pose.bones[fin['control']]
            tips0 = {c['bones'][-1]: tip(obj, c['bones'][-1]) for c in fin['chains']}
            ctrl.scale[1] = 0.2
            bpy.context.view_layer.update()
            tips1 = {k: tip(obj, k) for k in tips0}
            # Palms down: fingertips must drop and stay roughly within the hand's reach.
            drops = {k: round(tips0[k].z - tips1[k].z, 3) for k in tips0}
            print(label, limb, 'drop at fist', drops, 'bones', len(fin['chains']))
            moved = {k: (tips1[k] - tips0[k]).length for k in tips0}
            assert all(v > 0.04 for v in moved.values()), moved
            ctrl.scale[1] = 1.0
            bpy.context.view_layer.update()
            for k in tips0:
                assert (tip(obj, k) - tips0[k]).length < 1e-5
            ctrl.scale[1] = 0.6
            bpy.context.view_layer.update()
            half = {k: tips0[k].z - tip(obj, k).z for k in tips0}
            assert all(v > 0.005 for v in half.values()), half   # curls towards the palm (down)
            ctrl.scale[1] = 1.0
        for name, m in before.items():
            assert all(abs(a - b) < 1e-5 for ra, rb in zip(obj.data.bones[name].matrix_local, m) for a, b in zip(ra, rb))
        hands.flip(obj, info['limbs']['arm_l']['fingers'])
        ctrl = obj.pose.bones[info['limbs']['arm_l']['fingers']['control']]
        c0 = info['limbs']['arm_l']['fingers']['chains'][0]['bones'][-1]
        t0 = tip(obj, c0)
        ctrl.scale[1] = 0.2
        bpy.context.view_layer.update()
        assert tip(obj, c0).z > t0.z - 0.02, 'flip should bend away from the palm'
        ctrl.scale[1] = 1.0
        hands.flip(obj, info['limbs']['arm_l']['fingers'])
        print(label, 'OK')
    # no fingers at all: build still works
    obj = make('H_none', 1, 1, False)
    bpy.ops.object.mode_set(mode='EDIT')
    for b in [b for b in obj.data.edit_bones if b.name.startswith('index')]:
        obj.data.edit_bones.remove(b)
    bpy.ops.object.mode_set(mode='POSE')
    info = rig.build_rig(bpy.context, obj)
    assert all('fingers' not in limb for limb in info['limbs'].values())
    print('ALL OK')


if __name__ == '__main__':
    try:
        run()
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
