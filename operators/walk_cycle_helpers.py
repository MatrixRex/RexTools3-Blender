import math

import bpy
from mathutils import Quaternion

from ..core import notify
from ..core import walk_cycle_autofill
from ..core import walk_cycle_rig as wcr
from ..core.humanoid_map import blend_key
from .walk_cycle_creator import ROLE_PROPS


def _armature_poll(context):
    obj = context.active_object
    return obj is not None and obj.type == 'ARMATURE'


class REXTOOLS3_OT_walk_cycle_fit_stride(bpy.types.Operator):
    bl_idname = "rextools3.walk_cycle_fit_stride"
    bl_label = "Fit Legs"
    bl_description = ("Lower the body just enough for every IK leg to reach the current stride without locking straight. "
                      "Shortens the stride only if lowering the body is not enough")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _armature_poll(context)

    def execute(self, context):
        obj = context.active_object
        props = context.scene.rextools3_walk_cycle_props
        fit = wcr.fit_stride(obj, props, wcr.world_unit(obj))
        if fit is None:
            notify.warning("No assigned leg is the target of an IK constraint.")
            return {'CANCELLED'}
        stride, drop = fit
        old = props.stride_length
        props.body_drop = math.ceil(drop * 1000.0) / 1000.0
        props.stride_length = math.floor(stride * 100.0) / 100.0
        if props.stride_length < old - 1e-4:
            notify.warning(f"Body Drop {props.body_drop:.3f}, stride shortened to {props.stride_length:.2f}: "
                           "the legs can't reach further.")
        else:
            notify.success(f"Body Drop {props.body_drop:.3f}, stride {props.stride_length:.2f}.")
        return {'FINISHED'}


class REXTOOLS3_OT_walk_cycle_swap_legs(bpy.types.Operator):
    bl_idname = "rextools3.walk_cycle_swap_legs"
    bl_label = "Swap Hind and Front"
    bl_description = "Swap the bones in the hind and front leg slots"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        p = context.scene.rextools3_walk_cycle_props
        p.bone_leg_l, p.bone_arm_l = p.bone_arm_l, p.bone_leg_l
        p.bone_leg_r, p.bone_arm_r = p.bone_arm_r, p.bone_leg_r
        return {'FINISHED'}


class REXTOOLS3_OT_walk_cycle_clear_base(bpy.types.Operator):
    bl_idname = "rextools3.walk_cycle_clear_base"
    bl_label = "Reset Base Pose"
    bl_description = ("Forget the stored base pose and return the assigned bones (and tail, wings and weapon) to "
                      "rest. Their walk keys are removed. Pose the character again, then press Create Walk Cycle")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _armature_poll(context)

    def execute(self, context):
        from ..core import walk_cycle_keys as wck
        obj = context.active_object
        p = context.scene.rextools3_walk_cycle_props
        bases = []
        if p.use_tail:
            bases.append(p.bone_tail)
        if p.use_wings:
            bases += [p.bone_wing_l, p.bone_wing_r]
        if p.use_weapon:
            bases.append(p.bone_weapon)
        names = []
        for base in bases:
            bone = obj.data.bones.get(base) if base else None
            if bone is not None:
                names += [b.name for b in wck.deepest_chain(bone)]
        roles = [getattr(p, attr) for attr in ROLE_PROPS.values()] + [p.bone_weapon if p.use_weapon else '']
        roles = [n for n in dict.fromkeys(roles) if n and n in obj.pose.bones]
        if not names and not roles:
            notify.warning("No bones assigned.")
            return {'CANCELLED'}
        if obj.animation_data is None:
            obj.animation_data_create()
        if names:
            wck.clear_base_poses(obj, names)
        if roles:
            pbones = [obj.pose.bones[n] for n in roles]
            wck.clear_channels(obj, wck.role_paths(pbones))
            wck.forget_role_bases(obj, roles)
            for pb in pbones:
                pb.location = (0.0, 0.0, 0.0)
                wck.set_pose_rotation(pb, Quaternion())
        notify.success(f"Base pose cleared on {len(names) + len(roles)} bones.")
        return {'FINISHED'}


class REXTOOLS3_OT_walk_cycle_autofill(bpy.types.Operator):
    bl_idname = "rextools3.walk_cycle_autofill"
    bl_label = "Auto-Fill Bones"
    bl_description = ("Find the bones for the biped walk: the IK targets and body bones of a RexTools humanoid "
                      "controller rig (switching its limbs to IK), or common names such as Rigify and Mixamo")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _armature_poll(context)

    def execute(self, context):
        from ..core import humanoid_rig
        obj = context.active_object
        props = context.scene.rextools3_walk_cycle_props
        values, source, ik_limbs = walk_cycle_autofill.find_bones(obj)
        if not any(k.startswith('bone_') for k in values):
            notify.warning("No known bone names found. Assign the bones by hand.")
            return {'CANCELLED'}
        props.walk_mode = 'BIPEDAL'
        for key in [k for k in values if k.startswith('bone_')] + ['arm_mode']:
            setattr(props, key, values.get(key, getattr(props, key)))
        if values.get('use_weapon'):
            props.use_weapon = True
            props.bone_weapon = values['bone_weapon']
            props.weapon_hand = values['weapon_hand']
        switched = []
        for limb in ik_limbs:
            if obj.get(blend_key(limb), 1.0) < 0.5:
                try:
                    humanoid_rig.snap(context, obj, 'IK', limb=limb)
                    switched.append(limb)
                except ValueError as err:
                    notify.warning(f"Could not switch {limb} to IK: {err}")
        found = sum(1 for k in values if k.startswith('bone_') and k != 'bone_weapon')
        msg = f"Filled {found} bones from {'the Rex humanoid rig' if source == 'Rex' else 'bone names'}"
        if switched:
            msg += f"; switched {', '.join(switched)} to IK"
        if props.use_weapon:
            msg += f"; weapon: {props.bone_weapon}"
        notify.success(msg + ".")
        return {'FINISHED'}
