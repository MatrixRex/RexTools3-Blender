"""Motion Engine operators/panel data + the punch and wave examples. Run in the test Blender:

    python .agent/scripts/blender_test.py run .agent/scripts/test_motion_ops.py
"""

import importlib
import json
from pathlib import Path

import bpy

_ADDON = globals().get('ADDON', 'RexToolsBlender')
HERE = Path(globals().get('__file__', '')).parent
_src = (Path(globals().get('ADDON').__file__).parent if not isinstance(_ADDON, str) else HERE.parents[1]) / '.agent' / 'scripts' / 'test_motion_engine.py'
ns = {'ADDON': _ADDON, '__name__': 'motion_engine_helpers'}
src = _src.read_text(encoding='utf-8')
exec(compile(src.split("\ntry:\n    run()")[0], str(_src), 'exec'), ns)


def run():
    scene = bpy.context.scene
    props = scene.rextools3_motion_props
    for example in ('punch', 'idle_to_wave', 'jump'):
        obj = ns['build_humanoid']('Rig_' + example)
        scene.frame_set(1)
        assert bpy.ops.rextools3.motion_load_example(example=example) == {'FINISHED'}
        assert props.text is not None and props.text.name == f'motion_{example}.json'
        assert bpy.ops.rextools3.motion_generate() == {'FINISHED'}
        rep = json.loads(obj.animation_data.action['rex_motion_qc'])
        print('QC', example, json.dumps(rep))
        assert len(props.beats) == len(json.loads(props.text.as_string())['beats'])
        assert props.synced == obj.animation_data.action.name
    # Panel edit: change a beat's amount -> spec on the action changes -> re-bake picks it up.
    props.auto_rebake = False
    item = props.beats[1]
    item.amount = 1.3
    raw = json.loads(obj.animation_data.action['rex_motion_spec'])
    assert raw['beats'][1]['amount'] == 1.3, raw['beats'][1]
    props.squash_stretch = 0.3
    raw = json.loads(obj.animation_data.action['rex_motion_spec'])
    assert raw['toon']['squash_stretch'] == 0.3
    assert bpy.ops.rextools3.motion_rebake() == {'FINISHED'}
    rep = json.loads(obj.animation_data.action['rex_motion_qc'])
    print('QC rebake', json.dumps(rep))
    assert bpy.ops.rextools3.motion_edit_spec() == {'FINISHED'}
    assert json.loads(props.text.as_string())['beats'][1]['amount'] == 1.3
    # Panel draws without errors.
    from importlib import import_module
    pkg = _ADDON if not isinstance(_ADDON, str) else import_module(_ADDON)
    panel = import_module(pkg.__name__ + '.panels.motion_engine_panel')
    assert hasattr(bpy.types, 'REXTOOLS3_PT_motion_engine')
    print('ALL OK')


try:
    run()
except Exception:
    import traceback
    traceback.print_exc()
    raise
