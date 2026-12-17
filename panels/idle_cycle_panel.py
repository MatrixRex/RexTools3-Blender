from bpy.types import Panel

from ..core import idle_cycle as ic
from ..ui.utils import draw_call_to_action


class REXTOOLS3_PT_IdleCycle(Panel):
    bl_label = "Idle Cycle Creator"
    bl_idname = "REXTOOLS3_PT_idle_cycle"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RexTools3"
    bl_context = "posemode"
    bl_parent_id = "REXTOOLS3_PT_animation_tools"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        props = context.scene.rextools3_idle_cycle_props
        obj = context.active_object
        has_rig = obj is not None and obj.type == 'ARMATURE'

        box = layout.box()
        box.label(text="Preset", icon='PRESET')
        box.prop(props, "preset", text="")

        box = layout.box()
        box.label(text="Motion", icon='POSE_HLT')
        box.prop(props, "motion", slider=True, text=ic.describe_motion(props.motion))

        box = layout.box()
        box.label(text="Bones", icon='BONE_DATA')
        if has_rig:
            box.operator("rextools3.idle_cycle_autofill", icon='AUTOMERGE_ON')
            for attr in ("bone_hip", "bone_chest", "bone_head", "bone_arm_l", "bone_arm_r"):
                box.prop_search(props, attr, obj.data, "bones")
            box.row(align=True).prop(props, "arm_mode", expand=True)
            if props.arm_mode == 'FK':
                box.prop(props, "relax_arms", slider=True)
        else:
            box.label(text="Please select an armature", icon='ERROR')

        box = layout.box()
        box.label(text="Timing", icon='TIME')
        box.prop(props, "cycle_length")
        box.prop(props, "start_frame")
        box.prop(props, "overlap", slider=True)

        box = layout.box()
        box.label(text="Layers", icon='SEQ_STRIP_DUPLICATE')
        self._layer(box, props, "use_breath", ("breath_amount", "bob_amount", "breath_count"))
        self._layer(box, props, "use_shift", ("shift_amount", "shift_tilt", "shift_count"))
        self._layer(box, props, "use_drift", ("drift_amount", "drift_count"))
        self._layer(box, props, "use_head", ("head_amount", "head_count"))
        self._layer(box, props, "use_arms", ("arm_angle" if props.arm_mode == 'FK' else "arm_reach",))
        sub = self._layer(box, props, "use_tail", ("tail_amount",))
        if props.use_tail and has_rig:
            sub.prop_search(props, "bone_tail", obj.data, "bones")
        sub = self._layer(box, props, "use_weapon", ())
        if props.use_weapon:
            sub.prop(props, "weapon_mode")
            if has_rig:
                sub.prop_search(props, "bone_weapon", obj.data, "bones")
            if props.weapon_mode != 'WEAPON_BONE':
                sub.prop(props, "weapon_hold", slider=True)
            if props.bone_weapon or props.weapon_mode == 'WEAPON_BONE':
                sub.prop(props, "weapon_sway")

        box = layout.box()
        box.label(text="Output", icon='CON_FOLLOWPATH')
        box.prop(props, "use_base_pose")
        if props.use_base_pose:
            hint = box.column(align=True)
            hint.label(text="Pose the character standing, then Create", icon='INFO')
            hint.operator("rextools3.idle_cycle_clear_base", icon='LOOP_BACK')
        box.prop(props, "use_plant")
        if props.use_plant and has_rig:
            box.prop_search(props, "bone_leg_l", obj.data, "bones", text="Leg L")
            box.prop_search(props, "bone_leg_r", obj.data, "bones", text="Leg R")
            box.label(text="IK foot control, or the thigh of an FK leg", icon='INFO')
        box.prop(props, "rotation_only")
        box.prop(props, "replace_keys")
        box.prop(props, "set_frame_range")

        layout.separator()
        layout.prop(props, "auto_rebuild", icon='FILE_REFRESH', toggle=True)
        draw_call_to_action(layout, "rextools3.idle_cycle_creator", "Create Idle Cycle", icon='PLAY')

    @staticmethod
    def _layer(box, props, toggle, fields):
        box.prop(props, toggle, toggle=True)
        col = box.column(align=True)
        if getattr(props, toggle):
            for field in fields:
                col.prop(props, field)
        return col
