import bpy
from bpy.props import EnumProperty

from ..core import notify
from ..core import weapon_hold as wh
from ..core import weapon_hold_build as whb
from ..core.humanoid_map import TAG as RIG_TAG

_SLOT = EnumProperty(name="Slot", items=[('r', "weapon_r", ""), ('l', "weapon_l", "")])


def _armature(context):
    obj = context.active_object
    return obj if obj is not None and obj.type == 'ARMATURE' else None


class REXTOOLS3_OT_weapon_hold_setup(bpy.types.Operator):
    bl_idname = "rextools3.weapon_hold_setup"
    bl_label = "Set Up Hold"
    bl_description = ("Add the weapon bone under root, attach the weapon and lock the hands to it. "
                      "Builds the Rex controls first when the character has none")
    bl_options = {'REGISTER', 'UNDO'}

    slot: _SLOT

    @classmethod
    def poll(cls, context):
        return _armature(context) is not None and context.mode in {'POSE', 'OBJECT'}

    def invoke(self, context, event):
        obj = _armature(context)
        changes = []
        if RIG_TAG not in obj:
            changes.append("Rex IK controls will be built")
        if not whb.find_root(obj):
            changes.append("A 'root' bone will be added above the current top bones (changes the skeleton)")
        if changes:
            return context.window_manager.invoke_confirm(
                self, event, title="Set Up Hold", message=". ".join(changes) + ".")
        return self.execute(context)

    def execute(self, context):
        try:
            warnings = whb.build(context, _armature(context), self.slot)
        except ValueError as error:
            notify.error(str(error))
            return {'CANCELLED'}
        if warnings:
            notify.warning("Hold set up. " + ". ".join(warnings))
        else:
            notify.success(f"Hold set up on weapon_{self.slot}")
        return {'FINISHED'}


class REXTOOLS3_OT_weapon_hold_remove(bpy.types.Operator):
    bl_idname = "rextools3.weapon_hold_remove"
    bl_label = "Remove Hold"
    bl_description = "Detach the weapon and delete this hold's bones. The root bone and Rex controls stay"
    bl_options = {'REGISTER', 'UNDO'}

    slot: _SLOT

    @classmethod
    def poll(cls, context):
        obj = _armature(context)
        return obj is not None and wh.TAG in obj and context.mode in {'POSE', 'OBJECT'}

    def execute(self, context):
        try:
            whb.remove(context, _armature(context), self.slot)
        except ValueError as error:
            notify.error(str(error))
            return {'CANCELLED'}
        notify.success(f"Hold removed from weapon_{self.slot}")
        return {'FINISHED'}
