"""Operators that edit a humanoid control's bone shape in place."""

import bpy
from bpy.props import BoolProperty

from ..core import humanoid_shape_edit as shape_edit, notify
from ..core.humanoid_map import TAG


class REXTOOLS3_OT_humanoid_edit_shape(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_edit_shape'
    bl_label = 'Edit Bone Shape'
    bl_description = ('Edit the active bone\'s custom shape in Edit Mode, shown over the bone. '
                      'A shape shared by several bones is copied first unless "Edit Shared" is used')
    bl_options = {'REGISTER', 'UNDO'}

    unique: BoolProperty(name='Own Copy', description='Give this bone its own copy of a shared shape', default=True)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.type == 'ARMATURE' and obj.mode == 'POSE' and TAG in obj
                and obj.data.bones.active is not None and shape_edit.state(context.scene) is None)

    def execute(self, context):
        try:
            widget = shape_edit.begin(context, self.unique)
        except (ValueError, RuntimeError) as error:
            notify.error(str(error))
            return {'CANCELLED'}
        notify.info(f'Editing {widget.name}. Press Finish Shape Edit when done.')
        return {'FINISHED'}


class REXTOOLS3_OT_humanoid_finish_shape(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_finish_shape'
    bl_label = 'Finish Shape Edit'
    bl_description = 'Leave shape editing and return to the armature in Pose Mode'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return shape_edit.state(context.scene) is not None

    def execute(self, context):
        try:
            shape_edit.finish(context)
        except (ValueError, RuntimeError) as error:
            notify.error(str(error))
            return {'CANCELLED'}
        return {'FINISHED'}
