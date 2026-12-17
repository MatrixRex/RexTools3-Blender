"""Scene settings for the Motion Engine panel (Scene.rextools3_motion_props).

The beat list mirrors the spec stored on the active action; editing a slider writes that one value
back into the stored spec (so the spec stays the single source of truth) and can re-bake.
"""

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty,
                       PointerProperty, StringProperty)
from bpy.types import PropertyGroup

from ..core.motion import ease

EASE_ITEMS = [(k, k.replace('_', ' ').title(), d) for k, d in ease.PRESETS.items()]
EXAMPLES = [('jump', "Jump", "Crouch, ballistic jump forward, land and settle"),
            ('punch', "Punch", "Fight stance, wind-up, right cross, recover"),
            ('idle_to_wave', "Idle to Wave", "Relax, raise the right arm and wave")]


def _beat_edit(self, context):
    props = context.scene.rextools3_motion_props
    if props.syncing:
        return
    from . import motion_engine_ops as ops
    ops.write_beat(context, self)


def _global_edit(section, key):
    def update(self, context):
        if self.syncing:
            return
        from . import motion_engine_ops as ops
        ops.write_global(context, section, key, getattr(self, key))
    return update


class RexMotionBeat(PropertyGroup):
    index: IntProperty()
    pose: StringProperty(name="Pose")
    role: StringProperty(name="Role")
    locked: BoolProperty(name="Locked", description="Artist-keyed frame the solver keeps exactly")
    frame: IntProperty(name="Frame", min=0, description="Frame of this beat, counted from the spec start",
                       update=_beat_edit)
    hold: IntProperty(name="Hold", min=0, soft_max=24, description="Frames the pose is held (moving hold)",
                      update=_beat_edit)
    amount: FloatProperty(name="Amount", default=1.0, soft_min=0.0, soft_max=2.0, step=5,
                          description="How far the pose goes from the previous beat (1 = as in the library)",
                          update=_beat_edit)
    ease: EnumProperty(name="Ease", items=EASE_ITEMS, default='ease_in_out',
                       description="Spacing used to arrive at this beat", update=_beat_edit)


class RexMotionProps(PropertyGroup):
    source: EnumProperty(name="Spec Source", items=[
        ('TEXT', "Text", "Use a Text datablock (Text Editor)"),
        ('FILE', "File", "Use a .json file on disk")], default='TEXT')
    text: PointerProperty(name="Spec Text", type=bpy.types.Text, description="Text datablock with the spec JSON")
    filepath: StringProperty(name="Spec File", subtype='FILE_PATH', description=".json spec file")
    example: EnumProperty(name="Example", items=EXAMPLES, description="Example spec to load into a Text")
    beats: CollectionProperty(type=RexMotionBeat)
    synced: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    syncing: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    auto_rebake: BoolProperty(name="Auto Re-bake", default=True,
                              description="Re-bake shortly after a slider changes")
    gravity_scale: FloatProperty(name="Gravity", default=1.6, min=0.1, soft_max=3.0,
                                 description="Gravity multiplier (toon motion usually uses 1.3-2)",
                                 update=_global_edit('physics', 'gravity_scale'))
    squash_stretch: FloatProperty(name="Squash & Stretch", default=0.2, min=0.0, soft_max=0.5,
                                  update=_global_edit('toon', 'squash_stretch'))
    exaggeration: FloatProperty(name="Exaggeration", default=0.15, min=0.0, soft_max=0.6,
                                update=_global_edit('toon', 'exaggeration'))
    overshoot: FloatProperty(name="Overshoot", default=0.25, min=0.0, soft_max=1.0,
                             update=_global_edit('toon', 'overshoot'))


def register():
    bpy.types.Scene.rextools3_motion_props = PointerProperty(type=RexMotionProps)


def unregister():
    del bpy.types.Scene.rextools3_motion_props
