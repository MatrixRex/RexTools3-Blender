"""Spine/neck shapes, including unmapped extra bones. Run with --background --factory-startup --python."""
import sys
from pathlib import Path
import bpy
sys.path.insert(0, str(Path(__file__).resolve().parents[2].parent))
sys.path.insert(0, str(Path(__file__).parent))
from test_humanoid_fingers import make


def run():
    import RexToolsBlender as addon
    addon.register()
    from RexToolsBlender.core import humanoid_rig as rig
    obj = make('Sp', 5, 3, True)
    bpy.ops.object.mode_set(mode='EDIT')
    E = obj.data.edit_bones
    for name, head, tail, parent in (('spine.001', (0, 0, 2.7), (0, 0, 2.85), 'spine'), ('chest', (0, 0, 2.85), (0, 0, 3.0), 'spine.001'),
                                     ('neck', (0, 0, 3.0), (0, 0, 3.05), 'chest'), ('neck.001', (0, 0, 3.05), (0, 0, 3.1), 'neck')):
        b = E.new(name); b.head, b.tail, b.parent = head, tail, E[parent]
    E['head'].parent = E['neck.001']
    E['head'].head, E['head'].tail = (0, 0, 3.1), (0, 0, 3.4)
    for n in ('upper_arm.L', 'upper_arm.R'):
        E[n].parent = E['chest']
    bpy.ops.object.mode_set(mode='POSE')
    mapping = rig.detect_mapping(obj)
    mapping['spine'] = 'spine'
    mapping['chest'] = 'chest'
    mapping['neck'] = 'neck'
    print('MAPPED', {k: v for k, v in mapping.items() if k in ('pelvis', 'spine', 'chest', 'neck', 'head')})
    rig.build_rig(bpy.context, obj, mapping)
    shapes = {n: (obj.pose.bones[n].custom_shape.name if obj.pose.bones[n].custom_shape else None)
              for n in ('hips', 'spine', 'spine.001', 'chest', 'neck', 'neck.001', 'head')}
    print('SHAPES', shapes)
    for n in ('hips', 'spine', 'spine.001', 'chest', 'neck', 'neck.001'):
        assert shapes[n] == 'REX_Widget_hips', (n, shapes[n])
    assert shapes['head'] == 'REX_Widget_head'
    H = __import__('RexToolsBlender.core.humanoid_sizes', fromlist=['x']).character_height(
        obj, {k: v for k, v in mapping.items() if v})
    order = ['hips', 'spine', 'spine.001', 'chest', 'neck', 'neck.001']
    sizes = [obj.pose.bones[n].custom_shape_scale_xyz[0] / H for n in order]
    print('TAPER', [round(v, 3) for v in sizes])
    assert all(a > b for a, b in zip(sizes, sizes[1:])), 'sizes must shrink up the chain'
    assert sizes[-1] >= 0.5 * sizes[0], 'top neck bone must not become too small'
    print('SPINE OK')


try:
    run()
except Exception:
    import traceback; traceback.print_exc(); sys.exit(1)
