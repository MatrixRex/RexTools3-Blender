import time

import bpy
from mathutils import Quaternion, Vector

from ..core import idle_cycle as ic
from ..core import idle_cycle_rig as icr
from ..core import idle_cycle_weapon as icw
from ..core import humanoid_map
from ..core import notify
from ..core import walk_cycle_autofill
from ..core import walk_cycle_keys as wck
from ..core import walk_cycle_rig as wcr
from ..core import weapon_hold as wh

ROLE_PROPS = {
    'hip': "bone_hip",
    'chest': "bone_chest",
    'head': "bone_head",
    'arm_l': "bone_arm_l",
    'arm_r': "bone_arm_r",
}


def idle_settings(props, unit=1.0):
    """IdleSettings from the scene properties. ``unit`` converts world distances to armature space."""
    k = ic.motion_scale(props.motion)

    def amount(use, value):
        return value * k if use else 0.0

    fk = props.arm_mode == 'FK'
    return ic.IdleSettings(
        arm_fk=fk,
        breath=amount(props.use_breath, props.breath_amount),
        bob=amount(props.use_breath, props.bob_amount) * unit,
        breath_count=props.breath_count,
        shift=amount(props.use_shift, props.shift_amount) * unit,
        shift_tilt=amount(props.use_shift, props.shift_tilt),
        shift_count=props.shift_count,
        drift=amount(props.use_drift, props.drift_amount),
        drift_count=props.drift_count,
        head_look=amount(props.use_head, props.head_amount),
        head_count=props.head_count,
        arm_angle=amount(props.use_arms and fk, props.arm_angle),
        arm_reach=amount(props.use_arms and not fk, props.arm_reach) * unit,
        relax_arms=props.relax_arms if fk else 0.0,
        overlap=props.overlap,
        tail_sway=amount(props.use_tail, props.tail_amount),
        weapon_mode=props.weapon_mode if props.use_weapon else 'NONE',
        weapon_hold=props.weapon_hold,
        weapon_sway=amount(props.use_weapon, props.weapon_sway),
        rotation_only=props.rotation_only,
    )


def _armature_poll(context):
    obj = context.active_object
    return obj is not None and obj.type == 'ARMATURE'


def _under(bone, ancestor_name):
    while bone is not None:
        if bone.name == ancestor_name:
            return True
        bone = bone.parent
    return False


def _classify_legs(obj, props, body_bones, missing):
    """({side: (thigh, shin, foot)} FK legs, {side: (top, target, reach)} IK legs, notes)."""
    fk, ik, notes = {}, {}, []
    if not props.use_plant:
        return fk, ik, notes
    for side in ('l', 'r'):
        name = getattr(props, f"bone_leg_{side}")
        if not name:
            continue
        bone = obj.data.bones.get(name)
        if bone is None:
            missing.append(name)
            continue
        found = wcr.ik_chain(obj, name)
        if found is not None:
            hip = props.bone_hip
            if hip and _under(bone, hip):
                notes.append(f"foot control '{name}' is parented under the hip, so it will move with it")
            else:
                top, length = found
                ik[side] = (top.name, name, length)
            continue
        chain = [b.name for b in wck.deepest_chain(bone)][:3]
        if len(chain) < 3 or any(n in body_bones for n in chain):
            notes.append(f"leg '{name}' is not a thigh with a shin and foot below it, so it is not planted")
            continue
        fk[side] = tuple(chain)
    return fk, ik, notes


def _leg_plants(obj, fk_legs, hip_name):
    """LegPlant per FK leg, measured from the pose the legs are in now."""
    from ..core.idle_cycle_plant import LegPlant
    pb = obj.pose.bones
    pivot = pb[hip_name].head.copy() if hip_name else Vector()
    plants = {}
    for side, (thigh, shin, foot) in fk_legs.items():
        under = bool(hip_name) and _under(obj.data.bones[thigh], hip_name)
        plants[side] = LegPlant(pb[thigh].head, pb[shin].head, pb[foot].head, pivot, under)
    return plants


def _ik_guards(obj, ik_legs, hip_name):
    """ReachGuard per IK leg so hip motion never pulls an IK leg straight."""
    from ..core.idle_cycle_plant import ReachGuard
    pb = obj.pose.bones
    pivot = pb[hip_name].head.copy() if hip_name else Vector()
    guards = []
    for top, target, length in ik_legs.values():
        under = bool(hip_name) and _under(obj.data.bones[top], hip_name)
        guards.append(ReachGuard(pb[top].head, pb[target].head, pivot, under, length))
    return guards


def _fk_arm_chains(obj, props, seen):
    """Add forearm and hand roles below FK upper-arm bones for staggered follow-through."""
    extra = {}
    two_hand = props.use_weapon and props.weapon_mode in ('TWO_HAND_R', 'TWO_HAND_L')
    if props.arm_mode != 'FK' or (not props.use_arms and props.relax_arms <= 0.0 and not two_hand):
        return extra
    for side in ('l', 'r'):
        name = getattr(props, f"bone_arm_{side}")
        bone = obj.data.bones.get(name) if name else None
        if bone is None:
            continue
        chain = [b.name for b in wck.deepest_chain(bone)][1:3]
        for part, cname in zip(('forearm', 'hand'), chain):
            if cname in seen:
                break
            extra[f"{part}_{side}"] = cname
            seen[cname] = f"{part}_{side}"
    return extra


def _tail_names(obj, props, role_bones):
    bone = obj.data.bones.get(props.bone_tail) if props.use_tail and props.bone_tail else None
    if bone is None:
        return []
    return [b.name for b in wck.deepest_chain(bone) if b.name not in role_bones]


def _weapon_names(obj, props, role_bones):
    if not props.use_weapon or props.weapon_mode == 'WEAPON_BONE' or not props.bone_weapon:
        return []
    bone = obj.data.bones.get(props.bone_weapon)
    if bone is None:
        return []
    skip = set(role_bones) | wh.helper_bones(obj)
    return [b.name for b in wck.deepest_chain(bone) if b.name not in skip]


def _arm_follower(obj, props, roles):
    """Build two-bone FK arm sync data when a two-handed weapon grip is active."""
    if not props.use_weapon or props.arm_mode != 'FK' or props.weapon_mode not in ('TWO_HAND_R', 'TWO_HAND_L'):
        return None
    ms = 'r' if props.weapon_mode == 'TWO_HAND_R' else 'l'
    fs = 'l' if ms == 'r' else 'r'
    needed = (f"arm_{ms}", f"forearm_{ms}", f"arm_{fs}", f"forearm_{fs}")
    if not all(r in roles for r in needed):
        return None
    pb = obj.pose.bones
    pivot_role = 'chest' if 'chest' in roles else ('hip' if 'hip' in roles else None)
    pivot_name = roles[pivot_role] if pivot_role else None
    pivot = pb[pivot_name].head.copy() if pivot_name else Vector()
    m_wrist = pb[roles[f"hand_{ms}"]].head if f"hand_{ms}" in roles else pb[roles[f"forearm_{ms}"]].tail
    f_wrist = pb[roles[f"hand_{fs}"]].head if f"hand_{fs}" in roles else pb[roles[f"forearm_{fs}"]].tail
    under = bool(pivot_name) and _under(obj.data.bones[roles[f"arm_{fs}"]], pivot_name)
    solver = icw.ArmFollowSolver(
        pivot,
        pb[roles[f"arm_{ms}"]].head, pb[roles[f"forearm_{ms}"]].head, m_wrist,
        pb[roles[f"arm_{fs}"]].head, pb[roles[f"forearm_{fs}"]].head, f_wrist,
        1.0 if fs == 'l' else -1.0,
        under,
    )
    return {'side': fs, 'main_side': ms, 'pivot_role': pivot_role, 'solver': solver}


def _key_unkeyed_posed_bones(obj, skip_names, start_frame):
    """Key any posed bone not driven by the idle that lacks keyframes, so its stance persists."""
    existing = set()
    ad = obj.animation_data
    if ad and ad.action:
        from ..core import action_fcurves
        for fc in action_fcurves.list_fcurves(ad.action, action_fcurves.assigned_slot(ad)):
            existing.add(fc.data_path)
    for pb in obj.pose.bones:
        if pb.name in skip_names:
            continue
        r_prop = wck._rotation_prop(pb)
        r_path = wck._bone_path(pb, r_prop)
        if r_path not in existing and abs(wck._pose_quaternion(pb).angle) > 1e-4:
            pb.keyframe_insert(data_path=r_prop, frame=start_frame, group=pb.name)
        l_path = wck._bone_path(pb, "location")
        if l_path not in existing and Vector(pb.location).length > 1e-5:
            pb.keyframe_insert(data_path="location", frame=start_frame, group=pb.name)


def _fill_weapon_hold(obj, props):
    """Set the weapon layer from a Rex weapon hold, if one is set up."""
    holds = wh.read(obj)
    if not holds:
        return
    slot, record = next(iter(holds.items()))
    props.use_weapon = True
    props.bone_weapon = record['control']
    if record['type'] == 'TWO_WEAPON':     # the weapon carries both hands
        props.weapon_mode = 'WEAPON_BONE'
        return
    # The weapon rides the main hand: damp that arm.
    props.weapon_mode = 'ONE_HAND_R' if slot == 'r' else 'ONE_HAND_L'


def _in_fk(obj, limb):
    """True for a limb of a Rex rig whose IK controls are switched off, so keys on them do nothing."""
    info = walk_cycle_autofill.rex_info(obj)
    return bool(info) and limb in info.get('limbs', {}) and obj.get(humanoid_map.blend_key(limb), 0.0) < 0.5


def build_idle_cycle(context, obj, props, silent=False):
    """Build and key the idle loop on ``obj``. Returns True on success."""
    if obj is None or obj.type != 'ARMATURE':
        return False

    roles, missing, seen = {}, [], {}
    for role, attr in ROLE_PROPS.items():
        name = getattr(props, attr)
        if not name:
            continue
        if obj.pose.bones.get(name) is None:
            missing.append(name)
            continue
        if name in seen:
            if not silent:
                notify.error(f"Bone '{name}' is assigned to both {seen[name]} and {role}.")
            return False
        seen[name] = role
        roles[role] = name
    body_roles = list(roles.values())
    fk_legs, ik_legs, notes = _classify_legs(obj, props, set(body_roles), missing)
    for side, names in fk_legs.items():
        for part, name in zip(icr.LEG_PARTS, names):
            if name in seen:
                if not silent:
                    notify.error(f"Bone '{name}' is assigned to both {seen[name]} and the {side.upper()} leg.")
                return False
            seen[name] = f"{part}_{side}"
            roles[f"{part}_{side}"] = name
    roles.update(_fk_arm_chains(obj, props, seen))
    if props.use_weapon and props.weapon_mode == 'WEAPON_BONE':
        if not props.bone_weapon or obj.pose.bones.get(props.bone_weapon) is None:
            if not silent:
                notify.error("Assign a valid Weapon Bone for 'Both on Weapon Bone' mode.")
            return False
        for r in ('arm_l', 'arm_r', 'forearm_l', 'forearm_r', 'hand_l', 'hand_r'):
            roles.pop(r, None)
        roles['weapon'] = props.bone_weapon
    tail = _tail_names(obj, props, set(roles.values()))
    weapon_chain = _weapon_names(obj, props, set(roles.values()) | set(tail))
    if props.use_tail and props.bone_tail and obj.data.bones.get(props.bone_tail) is None:
        missing.append(props.bone_tail)
    if props.use_weapon and props.bone_weapon and props.weapon_mode != 'WEAPON_BONE' and obj.data.bones.get(props.bone_weapon) is None:
        missing.append(props.bone_weapon)
    if not roles and not tail and not weapon_chain:
        if not silent:
            notify.error("Assign at least one of Hip, Chest or Head first.")
        return False

    settings = idle_settings(props, wcr.world_unit(obj))
    start, length = props.start_frame, props.cycle_length
    frame = context.scene.frame_current
    if obj.animation_data is None:
        obj.animation_data_create()

    # The idle is added on top of the pose the bones are in: read it before any keys change.
    bases = {}
    if props.use_base_pose:
        captured = wck.capture_role_bases(obj, list(roles.values()), frame)
        bases = {role: captured[name] for role, name in roles.items()}
        _key_unkeyed_posed_bones(obj, set(roles.values()) | set(tail) | set(weapon_chain) | wh.helper_bones(obj),
                                     start)
    else:
        wck.forget_role_bases(obj, roles.values())
    tail_bases = wck.capture_base_poses(obj, tail, frame) if tail else {}
    weapon_bases = wck.capture_base_poses(obj, weapon_chain, frame) if weapon_chain else {}
    rig = icr.IdleRig(obj, roles, settings, bases)

    # Planted legs are measured from the held pose, so the bones that move them start from it.
    if props.replace_keys or fk_legs or ik_legs:
        wck.clear_channels(obj, wck.role_paths([obj.pose.bones[n] for n in roles.values()]))
        wck.reset_role_channels(rig, roles.keys())
    if props.replace_keys:
        wck.clear_channels(obj, wck.rotation_paths([obj.pose.bones[n] for n in tail + weapon_chain]))
    times = ic.sample_times(settings, length)
    two_hand = props.use_weapon and props.arm_mode == 'FK' and props.weapon_mode in ('TWO_HAND_R', 'TWO_HAND_L')
    if fk_legs or ik_legs or two_hand:
        context.scene.frame_set(frame)
        if fk_legs or ik_legs:
            rig.legs = _leg_plants(obj, fk_legs, roles.get('hip'))
            rig.reach_guards = _ik_guards(obj, ik_legs, roles.get('hip'))
            rig.fit_plant(times)
            if settings.plant_drop > 1e-6:
                notes.append(f"hips sit {settings.plant_drop / max(wcr.world_unit(obj), 1e-6) * 100:.1f} cm lower "
                             "so the legs can stay planted")
        if two_hand:
            rig.arm_follower = _arm_follower(obj, props, roles)
    keyed = sum(wck.key_role(rig, role, start, length, times) for role in rig.bones)
    if tail:
        keyed += wck.key_chain(obj, tail, lambda i, n, t: ic.tail_rotation(settings, i, n, t), 0.0,
                               start, length, tail_bases, times)
    if weapon_chain:
        keyed += wck.key_chain(obj, weapon_chain, lambda i, n, t: icw.weapon_chain_rotation(settings, i, n, t), 0.0,
                               start, length, weapon_bases, times)

    if props.set_frame_range:
        context.scene.frame_start = start
        context.scene.frame_end = start + length - 1
    context.scene.frame_set(frame)

    if not silent:
        msg = f"Idle loop ({length} frames) keyed on {len(rig.bones) + len(tail) + len(weapon_chain)} bones ({keyed} channels)."
        if notes:
            msg += " " + "; ".join(notes).capitalize() + "."
        if missing:
            notify.warning(msg + " Not found: " + ", ".join(missing) + ".")
        else:
            notify.success(msg)
    return True


AUTO_REBUILD_DELAY = 0.35
_AUTO_REBUILD = {"due": 0.0, "running": False}
_REDRAW_AREAS = {'VIEW_3D', 'DOPESHEET_EDITOR', 'GRAPH_EDITOR'}


def _redraw_animation_areas():
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type in _REDRAW_AREAS:
                area.tag_redraw()


def _auto_rebuild_tick():
    wait = _AUTO_REBUILD["due"] - time.time()
    if wait > 0.02:
        return wait
    ctx = bpy.context
    scene = getattr(ctx, "scene", None)
    props = getattr(scene, "rextools3_idle_cycle_props", None)
    obj = getattr(ctx, "active_object", None)
    if props is None or not props.auto_rebuild or obj is None or obj.type != 'ARMATURE' or ctx.mode != 'POSE':
        return None
    _AUTO_REBUILD["running"] = True
    try:
        build_idle_cycle(ctx, obj, props, silent=True)
    except Exception:
        pass
    finally:
        _AUTO_REBUILD["running"] = False
    _redraw_animation_areas()
    return None


def schedule_auto_rebuild():
    """Schedule a debounced idle cycle rebuild after ``AUTO_REBUILD_DELAY`` seconds."""
    if _AUTO_REBUILD["running"]:
        return
    _AUTO_REBUILD["due"] = time.time() + AUTO_REBUILD_DELAY
    if not bpy.app.timers.is_registered(_auto_rebuild_tick):
        bpy.app.timers.register(_auto_rebuild_tick, first_interval=AUTO_REBUILD_DELAY)


def cancel_auto_rebuild():
    """Cancel any pending debounced idle cycle rebuild timer."""
    if bpy.app.timers.is_registered(_auto_rebuild_tick):
        bpy.app.timers.unregister(_auto_rebuild_tick)


class REXTOOLS3_OT_idle_cycle_creator(bpy.types.Operator):
    bl_idname = "rextools3.idle_cycle_creator"
    bl_label = "Create Idle Cycle"
    bl_description = ("Generate a looping idle on the assigned bones from layers: breathing, weight shift, body "
                      "drift, head glances, arm follow-through and a tail. With Hold Pose on, it is added on top "
                      "of the pose the character is in")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _armature_poll(context) and context.mode == 'POSE'

    def execute(self, context):
        obj = context.active_object
        props = context.scene.rextools3_idle_cycle_props
        return {'FINISHED'} if build_idle_cycle(context, obj, props, silent=False) else {'CANCELLED'}


class REXTOOLS3_OT_idle_cycle_clear_base(bpy.types.Operator):
    bl_idname = "rextools3.idle_cycle_clear_base"
    bl_label = "Reset Hold Pose"
    bl_description = ("Forget the stored pose and return the assigned bones (and tail) to rest. Their idle keys are "
                      "removed. Pose the character again, then press Create Idle Cycle")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _armature_poll(context)

    def execute(self, context):
        obj = context.active_object
        p = context.scene.rextools3_idle_cycle_props
        roles = [getattr(p, attr) for attr in ROLE_PROPS.values()]
        for names in _classify_legs(obj, p, set(roles), [])[0].values():
            roles += names
        roles += _fk_arm_chains(obj, p, {n: n for n in roles if n}).values()
        if p.use_weapon and p.weapon_mode == 'WEAPON_BONE' and p.bone_weapon:
            roles.append(p.bone_weapon)
        roles = [n for n in dict.fromkeys(roles) if n and n in obj.pose.bones]
        tail = _tail_names(obj, p, set(roles))
        weapon_chain = _weapon_names(obj, p, set(roles) | set(tail))
        chains = tail + weapon_chain
        if not roles and not chains:
            notify.warning("No bones assigned.")
            return {'CANCELLED'}
        if obj.animation_data is None:
            obj.animation_data_create()
        if chains:
            wck.clear_base_poses(obj, chains)
        if roles:
            pbones = [obj.pose.bones[n] for n in roles]
            wck.clear_channels(obj, wck.role_paths(pbones))
            wck.forget_role_bases(obj, roles)
            for pb in pbones:
                pb.location = (0.0, 0.0, 0.0)
                wck.set_pose_rotation(pb, Quaternion())
        notify.success(f"Hold pose cleared on {len(roles) + len(chains)} bones.")
        return {'FINISHED'}


class REXTOOLS3_OT_idle_cycle_autofill(bpy.types.Operator):
    bl_idname = "rextools3.idle_cycle_autofill"
    bl_label = "Auto-Fill Bones"
    bl_description = "Find the hip, chest, head and arm bones of a RexTools humanoid rig or by common names (Rigify, Mixamo)"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _armature_poll(context)

    def execute(self, context):
        obj = context.active_object
        props = context.scene.rextools3_idle_cycle_props
        values, _source, _ik = walk_cycle_autofill.find_bones(obj)
        mapping = humanoid_map.detect_mapping(obj)
        found = 0
        for key in ROLE_PROPS.values():
            if values.get(key):
                setattr(props, key, values[key])
                found += 1
        for side in ('l', 'r'):
            name = "" if _in_fk(obj, f"leg_{side}") else values.get(f"bone_leg_{side}", "")
            if not (name and (wcr.ik_chain(obj, name) is not None or "ik" in name.lower())):
                name = mapping.get(f"thigh_{side}", "")   # an FK leg: the thigh, planted by the solve
            if name:
                setattr(props, f"bone_leg_{side}", name)
                found += 1
        if not found:
            notify.warning("No known bone names found. Assign the bones by hand.")
            return {'CANCELLED'}
        props.arm_mode = values.get('arm_mode', props.arm_mode)
        if _in_fk(obj, 'arm_l') or _in_fk(obj, 'arm_r'):
            # Animate the arms the way they are driven; an arm locked to a weapon ignores its FK keys.
            props.arm_mode = 'FK'
            for side in ('l', 'r'):
                if mapping.get(f"upper_arm_{side}"):
                    setattr(props, f"bone_arm_{side}", mapping[f"upper_arm_{side}"])
        _fill_weapon_hold(obj, props)
        notify.success(f"Filled {found} bones.")
        return {'FINISHED'}


def unregister():
    cancel_auto_rebuild()
