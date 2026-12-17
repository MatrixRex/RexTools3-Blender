"""Remove Controllers button for the Humanoid Controller Maker."""

import json
import bpy

from ..core import humanoid_remove, notify
from ..core import weapon_hold, weapon_hold_build
from ..core.humanoid_map import TAG


class REXTOOLS3_OT_humanoid_remove(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_remove'
    bl_label = 'Remove Controllers'
    bl_description = ('Delete the IK/pole/finger controls, helper bones, constraints and the keys on them, '
                      'so the controllers can be built again. Weapon holds are removed too. Original bones and FK animation stay')
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'ARMATURE' and TAG in obj and obj.mode in {'OBJECT', 'POSE'}

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        obj = context.active_object
        try:
            for slot in list(weapon_hold.read(obj)):     # holds depend on the controllers
                weapon_hold_build.remove(context, obj, slot)
            result = humanoid_remove.remove_rig(context, obj)
        except (ValueError, KeyError, RuntimeError) as error:
            obj.rex_humanoid_settings.status = str(error)
            notify.error(str(error))
            return {'CANCELLED'}
        obj.rex_humanoid_settings.status = json.dumps(result)
        notify.success(f"Controllers removed ({result['bones_removed']} bones, {result['keys_removed']} key curves)")
        return {'FINISHED'}
