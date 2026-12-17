import bpy
from bpy.types import Panel
from ..ui.utils import draw_section, draw_call_to_action
from ..core import walk_cycle_rig as wcr
from ..core import walk_cycle_speed as wcs

class REXTOOLS3_PT_AnimationTools(Panel):
    bl_label = "Animation Tools"
    bl_idname = "REXTOOLS3_PT_animation_tools"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RexTools3"
    bl_context = "posemode"

    @classmethod
    def poll(cls, context):
        try:
            addon_name = ".".join(__package__.split(".")[:3]) if __package__ and __package__.startswith("bl_ext.") else (__package__.partition('.')[0] if __package__ else "RexTools3")
            prefs = context.preferences.addons[addon_name].preferences
            if not prefs.enable_animation_tools:
                return False
        except Exception:
            pass
        return True

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        props = scene.rextools3_keyframe_offset_props

        # Keyframe Offset section
        col = draw_section(layout, "Keyframe Offset", icon='ANIM_DATA')

        # Direction toggle
        row = col.row(align=True)
        row.prop(props, "direction", expand=True)

        col.separator()

        # Offset Value input
        col.prop(props, "offset_value")

        col.separator()
        
        # Execute operator button using draw_call_to_action helper
        draw_call_to_action(col, "rextools3.keyframe_offset", "Offset Keyframes", icon='PLAY')

        # Walk Cycle Creator section
        layout.separator()
        _draw_walk_cycle(layout, context)


def _draw_walk_cycle(layout, context):
    header, body = layout.panel("rextools3_walk_cycle", default_closed=False)
    header.label(text="Walk Cycle Creator", icon='ARMATURE_DATA')
    if body is None:
        return
    props = context.scene.rextools3_walk_cycle_props
    quad = props.walk_mode == 'QUADRUPEDAL'
    col = body.column(align=True)

    row = col.row(align=True)
    row.prop(props, "walk_mode", expand=True)
    if quad:
        col.prop(props, "quad_gait")

    if not quad:
        box = col.box()
        box.label(text="Speed", icon='FORWARD')
        box.prop(props, "speed", slider=True, text=wcs.describe(props.speed))
        if props.speed > 0.0:
            box.prop(props, "speed_stride")
            box.prop(props, "speed_lift")
            box.prop(props, "speed_foot_gap", slider=True)
            box.prop(props, "speed_lean")
            box.prop(props, "speed_cadence")

    box = col.box()
    box.label(text="Bones", icon='BONE_DATA')
    obj = context.active_object
    if obj and obj.type == 'ARMATURE':
        if not quad:
            box.operator("rextools3.walk_cycle_autofill", icon='AUTOMERGE_ON')
        bones = obj.data
        box.prop_search(props, "bone_leg_l", bones, "bones", text="Hind L" if quad else "Leg L")
        box.prop_search(props, "bone_leg_r", bones, "bones", text="Hind R" if quad else "Leg R")
        box.prop_search(props, "bone_arm_l", bones, "bones", text="Front L" if quad else "Arm L")
        box.prop_search(props, "bone_arm_r", bones, "bones", text="Front R" if quad else "Arm R")
        box.prop_search(props, "bone_hip", bones, "bones")
        box.prop_search(props, "bone_chest", bones, "bones", text="Shoulders" if quad else "Chest")
        box.prop_search(props, "bone_head", bones, "bones", text="Head")
        if props.root_motion:
            box.prop_search(props, "bone_root", bones, "bones")
        if wcr.legs_swapped(obj, props):
            warn = box.column(align=True)
            warn.alert = True
            warn.label(text="Hind and front legs look swapped", icon='ERROR')
            warn.operator("rextools3.walk_cycle_swap_legs", icon='ARROW_LEFTRIGHT')
    else:
        box.label(text="Please select an armature", icon='ERROR')

    box = col.box()
    box.label(text="Timing", icon='TIME')
    box.prop(props, "cycle_length")
    if wcs.effective_cycle_length(props) != props.cycle_length:
        box.label(text=f"Cycle at this speed: {wcs.effective_cycle_length(props)} frames", icon='INFO')
    box.prop(props, "start_frame")
    box.prop(props, "duty_factor", text="Duty Factor (walk)" if props.speed > 0.0 and not quad else "Duty Factor")
    if quad:
        sub = box.column(align=True)
        sub.active = props.quad_gait == 'CUSTOM'
        row = sub.row(align=True)
        row.prop(props, "phase_leg_l")
        row.prop(props, "phase_leg_r")
        row = sub.row(align=True)
        row.prop(props, "phase_arm_l")
        row.prop(props, "phase_arm_r")

    box = col.box()
    box.label(text="Legs", icon='POSE_HLT')
    box.prop(props, "stride_length")
    box.prop(props, "step_height")
    box.prop(props, "foot_roll")
    box.prop(props, "body_drop")
    if obj and obj.type == 'ARMATURE':
        limits = wcr.stride_limits(obj, props, wcr.world_unit(obj))
        if limits:
            fit = min(limits.values())
            row = box.row(align=True)
            row.alert = wcs.effective_stride(props) > fit + 1e-4
            row.label(text=f"Legs reach a stride of {fit:.2f}" if fit > 0.005 else "Legs straight at rest",
                      icon='ERROR' if row.alert else 'INFO')
            row.operator("rextools3.walk_cycle_fit_stride", text="Fit")

    box = col.box()
    box.label(text="Body", icon='OUTLINER_OB_ARMATURE')
    box.prop(props, "weight", slider=True)
    box.prop(props, "hip_bob")
    box.prop(props, "hip_sway")
    box.prop(props, "hip_rotation")
    box.prop(props, "hip_tilt")
    box.prop(props, "chest_rotation", text="Shoulder Turn" if quad else "Chest Rotation")

    if not quad:
        box = col.box()
        box.label(text="Arms", icon='MOD_ARMATURE')
        row = box.row(align=True)
        row.prop(props, "arm_mode", expand=True)
        box.prop(props, "arm_swing_angle" if props.arm_mode == 'FK' else "arm_swing")
        box.prop(props, "arm_delay")

    if not quad:
        box = col.box()
        box.label(text="Weapon", icon='TOOL_SETTINGS')
        box.prop(props, "use_weapon", toggle=True)
        if props.use_weapon:
            if obj and obj.type == 'ARMATURE':
                box.prop_search(props, "bone_weapon", obj.data, "bones")
            box.prop(props, "weapon_hand")
            if props.weapon_hand != 'NONE':
                box.prop(props, "weapon_arm_swing", slider=True)
            box.prop(props, "weapon_sway")
            box.prop(props, "weapon_delay")

    box = col.box()
    box.label(text="Tail & Wings", icon='BONE_DATA')
    row = box.row(align=True)
    row.prop(props, "use_tail", toggle=True)
    row.prop(props, "use_wings", toggle=True)
    has_rig = obj and obj.type == 'ARMATURE'
    if props.use_tail:
        sub = box.column(align=True)
        if has_rig:
            sub.prop_search(props, "bone_tail", obj.data, "bones")
        sub.prop(props, "tail_swing")
        sub.prop(props, "tail_bob")
        sub.prop(props, "tail_delay")
    if props.use_wings:
        sub = box.column(align=True)
        if has_rig:
            sub.prop_search(props, "bone_wing_l", obj.data, "bones")
            sub.prop_search(props, "bone_wing_r", obj.data, "bones")
        sub.prop(props, "wing_bounce")
        sub.prop(props, "wing_delay")

    box = col.box()
    box.label(text="Output", icon='CON_FOLLOWPATH')
    box.prop(props, "use_base_pose")
    if props.use_base_pose:
        hint = box.column(align=True)
        hint.label(text="Pose the character standing, then Create", icon='INFO')
        hint.operator("rextools3.walk_cycle_clear_base", icon='LOOP_BACK')
    box.prop(props, "root_motion")
    box.prop(props, "replace_keys")
    box.prop(props, "set_frame_range")

    k = wcs.active(props)
    travel = wcs.effective_stride(props) / max(wcs.duty(props.duty_factor, k), 0.05)
    fps = context.scene.render.fps / context.scene.render.fps_base
    speed = travel * fps / max(wcs.effective_cycle_length(props), 1)
    col.label(text=f"Travel {travel:.2f} m per cycle, {speed:.2f} m/s", icon='INFO')

    col.separator()
    label = "Create " + (wcs.describe(props.speed) if not quad else "Walk") + " Cycle"
    draw_call_to_action(col, "rextools3.walk_cycle_creator", label, icon='PLAY')
