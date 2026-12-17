"""Motion Engine operators: generate from a spec, re-bake, load examples, edit the stored spec."""

import json
from pathlib import Path

import bpy
from bpy.props import EnumProperty

from ..core import notify
from ..core.motion import bake as motion_bake
from ..core.motion import spec as specs
from .motion_engine_props import EXAMPLES

EXAMPLE_DIR = Path(__file__).resolve().parents[1] / "core" / "motion" / "examples"
QC_TEXT = "Rex Motion QC"
_timer = {'pending': False}


def _armature(context):
    obj = context.active_object
    return obj if obj is not None and obj.type == 'ARMATURE' and obj.mode != 'EDIT' else None


def stored_spec(obj):
    ad = obj.animation_data if obj else None
    return specs.stored(ad.action) if ad and ad.action else None


def sync_panel(context, obj):
    """Fill the panel's beat list and sliders from the spec on ``obj``'s action."""
    props = context.scene.rextools3_motion_props
    raw = stored_spec(obj)
    props.syncing = True
    try:
        props.beats.clear()
        if raw is None:
            props.synced = ''
            return
        full, _ = specs.normalize(raw)
        for b in full['beats']:
            item = props.beats.add()
            item.index, item.pose, item.role = b['index'], b['pose'], b['role']
            item.locked = b['pose'].startswith('@locked')
            item.frame, item.hold, item.amount, item.ease = b['f'], b['hold'], b['amount'], b['ease']
        props.gravity_scale = full['physics'].get('gravity_scale', 1.0)
        for key in ('squash_stretch', 'exaggeration', 'overshoot'):
            setattr(props, key, full['toon'].get(key, 0.0))
        props.synced = obj.animation_data.action.name
    finally:
        props.syncing = False


def _store_and_rebake(context, obj, raw):
    specs.store(obj.animation_data.action, raw)
    if context.scene.rextools3_motion_props.auto_rebake:
        schedule_rebake()


def write_beat(context, item):
    obj = _armature(context)
    raw = stored_spec(obj)
    if raw is None or item.index >= len(raw.get('beats', [])):
        return
    beat = raw['beats'][item.index]
    if not item.locked or not str(beat['pose'])[len('@locked'):].startswith(':'):
        beat['f'] = item.frame
    beat['hold'] = item.hold
    beat['amount'] = round(item.amount, 3)
    beat['ease'] = item.ease
    for key, default in (('hold', 0), ('amount', 1.0)):   # keep the spec short
        if beat[key] == default:
            del beat[key]
    _store_and_rebake(context, obj, raw)


def write_global(context, section, key, value):
    obj = _armature(context)
    raw = stored_spec(obj)
    if raw is None:
        return
    raw.setdefault(section, {})[key] = round(value, 3)
    _store_and_rebake(context, obj, raw)


def _qc_text(report):
    text = bpy.data.texts.get(QC_TEXT) or bpy.data.texts.new(QC_TEXT)
    text.from_string(json.dumps(report, indent=1))


def _run(context, obj, source=None):
    """Bake (or re-bake when ``source`` is None); returns the report or None after notifying."""
    try:
        report = motion_bake.bake(context, obj, source) if source is not None else motion_bake.rebake(context, obj)
    except (ValueError, OSError) as e:
        notify.error(str(e))
        return None
    _qc_text(report)
    sync_panel(context, obj)
    if report['ok']:
        notify.success(f"Motion baked: {report['frames'][0]}-{report['frames'][1]}, QC clean")
    else:
        notify.warning(f"Motion baked with {len(report['issues'])} QC issue(s): {report['issues'][0]}")
    return report


def _rebake_timer():
    _timer['pending'] = False
    context = bpy.context
    obj = _armature(context)
    if obj is not None and stored_spec(obj) is not None:
        _run(context, obj)
    return None


def schedule_rebake(delay=0.35):
    if bpy.app.timers.is_registered(_rebake_timer):
        bpy.app.timers.unregister(_rebake_timer)
    bpy.app.timers.register(_rebake_timer, first_interval=delay)
    _timer['pending'] = True


class REXTOOLS3_OT_motion_generate(bpy.types.Operator):
    bl_idname = "rextools3.motion_generate"
    bl_label = "Generate Motion"
    bl_description = ("Solve the motion spec on the active armature and key it into its action. "
                      "@start uses the pose on the start frame; @locked keeps artist keys exactly")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _armature(context) is not None

    def execute(self, context):
        props = context.scene.rextools3_motion_props
        if props.source == 'TEXT':
            if props.text is None:
                notify.error("Pick a Text with the spec, or load an example")
                return {'CANCELLED'}
            source = props.text.as_string()
        else:
            path = bpy.path.abspath(props.filepath)
            if not props.filepath or not Path(path).is_file():
                notify.error("Pick a .json spec file")
                return {'CANCELLED'}
            source = path
        return {'FINISHED'} if _run(context, _armature(context), source) else {'CANCELLED'}


class REXTOOLS3_OT_motion_rebake(bpy.types.Operator):
    bl_idname = "rextools3.motion_rebake"
    bl_label = "Re-bake Motion"
    bl_description = "Solve again from the spec stored on the active action (after slider or key edits)"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return stored_spec(_armature(context)) is not None

    def execute(self, context):
        return {'FINISHED'} if _run(context, _armature(context)) else {'CANCELLED'}


class REXTOOLS3_OT_motion_sync(bpy.types.Operator):
    bl_idname = "rextools3.motion_sync"
    bl_label = "Load Beats"
    bl_description = "Show the beats of the spec stored on the active action"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return stored_spec(_armature(context)) is not None

    def execute(self, context):
        sync_panel(context, _armature(context))
        return {'FINISHED'}


class REXTOOLS3_OT_motion_load_example(bpy.types.Operator):
    bl_idname = "rextools3.motion_load_example"
    bl_label = "Load Example"
    bl_description = "Copy an example spec into a Text datablock and use it as the spec source"
    bl_options = {'REGISTER', 'UNDO'}

    example: EnumProperty(name="Example", items=EXAMPLES)

    @classmethod
    def poll(cls, context):
        return True

    def execute(self, context):
        path = EXAMPLE_DIR / f"{self.example}.json"
        name = f"motion_{self.example}.json"
        text = bpy.data.texts.get(name) or bpy.data.texts.new(name)
        text.from_string(path.read_text(encoding='utf-8'))
        props = context.scene.rextools3_motion_props
        props.source, props.text = 'TEXT', text
        notify.info(f"Loaded {name}; edit it in the Text Editor, then Generate")
        return {'FINISHED'}


class REXTOOLS3_OT_motion_edit_spec(bpy.types.Operator):
    bl_idname = "rextools3.motion_edit_spec"
    bl_label = "Spec to Text"
    bl_description = "Copy the spec stored on the active action into a Text datablock for editing"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return stored_spec(_armature(context)) is not None

    def execute(self, context):
        obj = _armature(context)
        raw = stored_spec(obj)
        name = obj.animation_data.action.name + ".json"
        text = bpy.data.texts.get(name) or bpy.data.texts.new(name)
        text.from_string(json.dumps(raw, indent=1))
        props = context.scene.rextools3_motion_props
        props.source, props.text = 'TEXT', text
        notify.info(f"Spec copied to {name}")
        return {'FINISHED'}


def unregister():
    if bpy.app.timers.is_registered(_rebake_timer):
        bpy.app.timers.unregister(_rebake_timer)
