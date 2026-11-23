"""Finger chain assignment and curl direction for the humanoid hand controllers."""

import bpy
from bpy.props import StringProperty, IntProperty

from ..core import humanoid_rig as rig, humanoid_fingers as hands, notify
from ..core.humanoid_map import TAG


class REXTOOLS3_OT_humanoid_finger_add(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_finger_add'
    bl_label = 'Add Finger Chain'
    bl_description = 'Add a finger: pick its first bone; its single-child descendants curl with it'
    bl_options = {'REGISTER', 'UNDO'}

    limb: StringProperty()

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'ARMATURE' and TAG not in obj

    def execute(self, context):
        obj = context.active_object
        item = obj.rex_humanoid_settings.fingers.add()
        item.limb = self.limb
        bone = obj.data.bones.active if obj.mode == 'POSE' else None
        if bone:
            item.bone = bone.name
        return {'FINISHED'}


class REXTOOLS3_OT_humanoid_finger_remove(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_finger_remove'
    bl_label = 'Remove Finger Chain'
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty()

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'ARMATURE' and TAG not in obj

    def execute(self, context):
        fingers = context.active_object.rex_humanoid_settings.fingers
        if 0 <= self.index < len(fingers):
            fingers.remove(self.index)
        return {'FINISHED'}


class REXTOOLS3_OT_humanoid_flip_curl(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_flip_curl'
    bl_label = 'Flip Curl Direction'
    bl_description = 'Reverse the curl direction of this hand if the fingers bend backwards'
    bl_options = {'REGISTER', 'UNDO'}

    limb: StringProperty()

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'ARMATURE' and TAG in obj

    def execute(self, context):
        try:
            data = rig.info(context.active_object)
            if 'fingers' not in data['limbs'].get(self.limb, {}):
                raise ValueError('No finger controller on ' + self.limb)
            hands.flip(context.active_object, data['limbs'][self.limb]['fingers'])
            context.active_object.update_tag()
        except (ValueError, KeyError) as error:
            notify.error(str(error))
            return {'CANCELLED'}
        return {'FINISHED'}
