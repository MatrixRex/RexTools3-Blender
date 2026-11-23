"""Shown while a bone shape is being edited, when the armature panel is hidden."""

import bpy

from ..core import humanoid_shape_edit as shape_edit
from ..ui.utils import draw_section, draw_call_to_action


class REXTOOLS3_PT_humanoid_shape_edit(bpy.types.Panel):
    bl_label = 'Bone Shape Editing'
    bl_idname = 'REXTOOLS3_PT_humanoid_shape_edit'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'RexTools3'

    @classmethod
    def poll(cls, context):
        return shape_edit.state(context.scene) is not None

    def draw(self, context):
        data = shape_edit.state(context.scene)
        col = draw_section(self.layout, 'Editing ' + data['bone'], icon='EDITMODE_HLT')
        col.label(text='Shape: ' + data['widget'])
        col.label(text='Edit the mesh over the bone')
        draw_call_to_action(col, 'rextools3.humanoid_finish_shape', 'Finish Shape Edit', icon='CHECKMARK')
