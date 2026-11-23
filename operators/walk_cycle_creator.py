import bpy

from ..core import notify
from ..core import walk_cycle as wc
from ..core import walk_cycle_keys as wck
from ..core import walk_cycle_rig as wcr
from ..core import walk_cycle_appendages as wca
from ..core import walk_cycle_speed as wcs

ROLE_PROPS = {
    'leg_l': "bone_leg_l",
    'leg_r': "bone_leg_r",
    'arm_l': "bone_arm_l",
    'arm_r': "bone_arm_r",
    'hip': "bone_hip",
    'chest': "bone_chest",
    'head': "bone_head",
    'root': "bone_root",
}


def gait_settings(props, unit=1.0, obj=None):
    """GaitSettings from the scene properties. ``unit`` converts world distances to armature space."""
    quad = props.walk_mode == 'QUADRUPEDAL'
    k = wcs.active(props)
    if quad:
        phases = {
            'leg_l': props.phase_leg_l, 'leg_r': props.phase_leg_r,
            'arm_l': props.phase_arm_l, 'arm_r': props.phase_arm_r,
        }
    else:
        phases = dict(wc.BIPED_PHASES)
    return wc.GaitSettings(
        quadruped=quad,
        duty=wcs.duty(props.duty_factor, k),
        phases=phases,
        stride=props.stride_length * wcs.stride_factor(props) * unit,
        step_height=props.step_height * wcs.lift_factor(props) * unit,
        foot_roll=props.foot_roll * wcs.factor('foot_roll', k),
        hip_bob=props.hip_bob * wcs.factor('hip_bob', k) * unit,
        hip_sway=props.hip_sway * wcs.factor('hip_sway', k) * unit,
        hip_rotation=props.hip_rotation * wcs.factor('hip_rotation', k),
        hip_tilt=props.hip_tilt,
        chest_rotation=props.chest_rotation * wcs.factor('chest_rotation', k),
        arm_fk=props.arm_mode == 'FK',
        arm_swing=props.arm_swing * wcs.factor('arm_swing', k) * unit,
        arm_swing_angle=props.arm_swing_angle * wcs.factor('arm_swing_angle', k),
        arm_delay=props.arm_delay,
        weight=props.weight,
        body_drop=props.body_drop * unit,
        tail_swing=props.tail_swing,
        tail_bob=props.tail_bob,
        tail_delay=props.tail_delay,
        wing_bounce=props.wing_bounce,
        wing_delay=props.wing_delay,
        root_motion=props.root_motion,
        lean=wcs.lean(props.speed_lean, k),
        arm_hold=_arm_hold(props),
        weapon_sway=props.weapon_sway,
        weapon_delay=props.weapon_delay,
        foot_shift=_foot_shift(props, obj),
    )


def _foot_shift(props, obj):
    """Sideways offset that brings the feet toward the centre line as speed rises."""
    if obj is None or props.walk_mode == 'QUADRUPEDAL':
        return {}
    narrow = 1.0 - wcs.gap_factor(props)
    out = {}
    for role in ('leg_l', 'leg_r'):
        bone = obj.data.bones.get(getattr(props, ROLE_PROPS[role]))
        if bone is not None and narrow > 1e-6:
            out[role] = -bone.head_local.x * narrow
    return out


def _arm_hold(props):
    """Share of the arm swing each arm keeps while it holds the weapon."""
    if not props.use_weapon or props.walk_mode == 'QUADRUPEDAL':
        return {}
    sides = {'LEFT': ('arm_l',), 'RIGHT': ('arm_r',), 'BOTH': ('arm_l', 'arm_r')}.get(props.weapon_hand, ())
    return {role: props.weapon_arm_swing for role in sides}


class REXTOOLS3_OT_walk_cycle_creator(bpy.types.Operator):
    bl_idname = "rextools3.walk_cycle_creator"
    bl_label = "Create Walk Cycle"
    bl_description = ("Generate a looping walk cycle on the assigned bones: planted feet with heel-toe roll, "
                      "hip bob, sway and rotation, counter-rotating chest, and arm swing")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'ARMATURE' and context.mode == 'POSE'

    def execute(self, context):
        obj = context.active_object
        props = context.scene.rextools3_walk_cycle_props

        roles, missing, seen = {}, [], {}
        for role, attr in ROLE_PROPS.items():
            name = getattr(props, attr)
            if not name:
                continue
            if obj.pose.bones.get(name) is None:
                missing.append(name)
                continue
            if name in seen:
                notify.error(f"Bone '{name}' is assigned to both {seen[name]} and {role}.")
                return {'CANCELLED'}
            seen[name] = role
            roles[role] = name
        carried = self._carried_arms(obj, props)
        if carried:
            # Hands attached to the weapon ride it: the weapon moves with the body, the arms stay put.
            for role in carried:
                roles.pop(role, None)
            roles['weapon'] = props.bone_weapon
        if 'leg_l' not in roles or 'leg_r' not in roles:
            notify.error("Assign both leg bones (Leg L and Leg R) first.")
            return {'CANCELLED'}

        unit = wcr.world_unit(obj)
        settings = gait_settings(props, unit, obj)
        chains = self._chains(obj, props, settings, set(v for r, v in roles.items() if r != 'weapon'), missing)

        start = props.start_frame
        length = wcs.effective_cycle_length(props)

        if obj.animation_data is None:
            obj.animation_data_create()
        # The walk is added on top of the pose the bones are in: read it before any keys change.
        bases = self._role_bases(obj, props, roles, context.scene.frame_current)
        rig = wck.WalkRig(obj, roles, settings, bases)
        # Tail and wings are additive: read their base pose before any of their keys change.
        chain_names = [n for names, _, _ in chains for n in names]
        own = [n for n in chain_names if n not in roles.values()]   # the weapon's base came with the roles
        chain_bases = wck.capture_base_poses(obj, own, context.scene.frame_current)
        if 'weapon' in roles:
            chain_bases[roles['weapon']] = bases['weapon'][1]
        if props.replace_keys:
            wck.clear_channels(obj, wck.rotation_paths([obj.pose.bones[n] for n in chain_names]))
        if props.replace_keys:
            pbones = [obj.pose.bones[n] for n in roles.values()]
            wck.clear_channels(obj, wck.role_paths(pbones))
            action = obj.animation_data.action
            if action is not None and action.get(wck.OBJECT_MOTION_TAG):
                wck.clear_channels(obj, {"location"})
                del action[wck.OBJECT_MOTION_TAG]
            wck.reset_role_channels(rig, roles.keys())

        keyed = 0
        for role in rig.bones:
            keyed += wck.key_role(rig, role, start, length)
        if rig.object_root:
            keyed += wck.key_object_root(rig, start, length)
        for names, rotation_at, delay in chains:
            keyed += wck.key_chain(obj, names, rotation_at, delay, start, length, chain_bases)

        if props.set_frame_range:
            context.scene.frame_start = start
            context.scene.frame_end = start + length - 1
        context.scene.frame_set(context.scene.frame_current)

        bone_count = len(rig.bones) + sum(len(names) for names, _, _ in chains)
        kind = wcs.describe(wcs.active(props)).lower()
        msg = f"{kind.capitalize()} cycle ({length} frames) keyed on {bone_count} bones ({keyed} channels)."
        problems = []
        if missing:
            problems.append("Not found: " + ", ".join(missing))
        if wcr.legs_swapped(obj, props):
            problems.append("Hind and front legs look swapped")
        limits = wcr.stride_limits(obj, props, unit)
        stride = wcs.effective_stride(props)
        over = [n for n, lim in limits.items() if stride > lim + 1e-4]
        if over:
            problems.append(f"{', '.join(over)} overstretch: max stride {min(limits.values()):.2f}")
        if problems:
            notify.warning(msg + " " + ". ".join(problems) + ".")
        else:
            notify.success(msg)
        return {'FINISHED'}

    def _carried_arms(self, obj, props):
        """Arm roles whose bone is attached to the weapon bone by a Child Of constraint."""
        if not props.use_weapon or props.walk_mode != 'BIPEDAL' or obj.pose.bones.get(props.bone_weapon) is None:
            return []
        out = []
        for role, attr in (('arm_l', 'bone_arm_l'), ('arm_r', 'bone_arm_r')):
            pb = obj.pose.bones.get(getattr(props, attr))
            if pb is not None and any(c.type == 'CHILD_OF' and c.subtarget == props.bone_weapon and not c.mute
                                      for c in pb.constraints):
                out.append(role)
        return out

    def _role_bases(self, obj, props, roles, frame):
        """{role: (location, rotation)} base pose of the assigned bones, empty when Keep Base Pose is off."""
        if not props.use_base_pose:
            wck.forget_role_bases(obj, roles.values())
            return {}
        captured = wck.capture_role_bases(obj, list(roles.values()), frame)
        return {role: captured[name] for role, name in roles.items()}

    def _chains(self, obj, props, s, role_bones, missing):
        """[(bone names, rotation function, delay)] for the enabled tail, wings and weapon."""
        wanted = []
        if props.use_weapon and props.bone_weapon and props.walk_mode == 'BIPEDAL':
            wanted.append((props.bone_weapon, lambda i, n, t: wca.weapon_rotation(s, i, n, t), s.weapon_delay))
        if props.use_tail and props.bone_tail:
            wanted.append((props.bone_tail, lambda i, n, t: wca.tail_rotation(s, i, n, t), s.tail_delay))
        if props.use_wings:
            for name in (props.bone_wing_l, props.bone_wing_r):
                bone = obj.data.bones.get(name) if name else None
                if name and bone is None:
                    missing.append(name)
                if bone is None:
                    continue
                sign = 1.0 if bone.head_local.x >= 0.0 else -1.0
                wanted.append((name, lambda i, n, t, sg=sign: wca.wing_rotation(s, sg, i, n, t),
                               s.wing_delay))
        chains = []
        for base, rotation_at, delay in wanted:
            bone = obj.data.bones.get(base)
            if bone is None:
                if base not in missing:
                    missing.append(base)
                continue
            names = [b.name for b in wck.deepest_chain(bone) if b.name not in role_bones]
            if names:
                chains.append((names, rotation_at, delay))
        return chains
