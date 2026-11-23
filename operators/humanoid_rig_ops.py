"""UI and agent-callable operators. Heavy work lives in core/humanoid_*.py."""

import json
import bpy
from bpy.props import StringProperty, EnumProperty, BoolProperty

from ..core import humanoid_rig as rig, notify
from ..core.humanoid_map import TAG, ROLES
from ..core import humanoid_visibility, humanoid_fingers as hands
from ..core.humanoid_bake import action_range

MODES = [('IK', 'IK', 'Use IK target and pole'), ('FK', 'FK', 'Use original FK bones')]
LIMB_ITEMS = [('ALL', 'All Limbs', 'All configured limbs')] + [
    (key, key.replace('_', ' ').title(), '') for key in rig.LIMBS]


def _armature(context):
    obj = context.active_object
    return obj is not None and obj.type == 'ARMATURE' and obj.mode in {'OBJECT', 'POSE'}


def _mapping(obj, text):
    if text:
        return json.loads(text)
    return {item.role: item.bone for item in obj.rex_humanoid_settings.mapping}


def _save_mapping(obj, mapping):
    settings = obj.rex_humanoid_settings
    settings.mapping.clear()
    for role in ROLES:
        item = settings.mapping.add()
        item.role = role
        item.bone = mapping.get(role, '')


def _error(context, error):
    context.active_object.rex_humanoid_settings.status = str(error)
    notify.error(str(error))
    return {'CANCELLED'}


def register():
    humanoid_visibility.register_handlers()


def unregister():
    humanoid_visibility.unregister_handlers()


class REXTOOLS3_OT_humanoid_detect(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_detect'
    bl_label = 'Detect Humanoid Bones'
    bl_description = 'Suggest common humanoid names; review all assignments before building'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _armature(context) and TAG not in context.active_object

    def execute(self, context):
        obj = context.active_object
        mapping = rig.detect_mapping(obj)
        _save_mapping(obj, mapping)
        full = {k: v for k, v in mapping.items() if v}
        hands.to_settings(obj, {k: e for k, e in hands.detect_fingers(obj, full).items()
                                if all(full.get(r) for r in rig.LIMBS[k])})
        obj.rex_humanoid_settings.status = 'Review bone assignments, then validate or build'
        return {'FINISHED'}


class REXTOOLS3_OT_humanoid_build(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_build'
    bl_label = 'Build Humanoid Controllers'
    bl_description = 'Add minimal IK controls and FK visuals, preserving original animation in FK'
    bl_options = {'REGISTER', 'UNDO'}

    mapping_json: StringProperty(name='Bone Map JSON', description='Role to bone name JSON; empty uses panel mapping')
    fingers_json: StringProperty(name='Fingers JSON', description='Limb to finger roots JSON; empty uses panel fingers')
    validate_only: BoolProperty(name='Validate Only', default=False)

    @classmethod
    def poll(cls, context):
        return _armature(context) and TAG not in context.active_object

    def execute(self, context):
        obj = context.active_object
        try:
            mapping = _mapping(obj, self.mapping_json)
            fingers = json.loads(self.fingers_json) if self.fingers_json else hands.from_settings(obj)
            check = rig.validate_mapping(obj, mapping, fingers)
            obj.rex_humanoid_settings.status = json.dumps(check)
            if self.validate_only:
                if not check['valid']:
                    notify.warning('; '.join(check['errors']))
                else:
                    notify.success('Humanoid bone map is valid')
                return {'FINISHED'}
            if not check['valid']:
                raise ValueError('; '.join(check['errors']))
            rig.build_rig(context, obj, mapping, fingers, obj.rex_humanoid_settings.align_controls,
                          obj.rex_humanoid_settings.control_size)
            _save_mapping(obj, mapping)
            obj.rex_humanoid_settings.status = 'Controllers ready in FK; existing animation preserved'
            notify.success('Humanoid controllers ready')
        except (ValueError, RuntimeError, TypeError) as error:
            return _error(context, error)
        return {'FINISHED'}


class REXTOOLS3_OT_humanoid_snap(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_snap'
    bl_label = 'Match and Switch IK / FK'
    bl_description = 'Match the visible pose before switching, and optionally key both representations'
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(items=MODES, default='IK')
    limb: EnumProperty(items=LIMB_ITEMS, default='ALL')
    keyframe: BoolProperty(name='Insert Keys', default=True)

    @classmethod
    def poll(cls, context):
        return _armature(context) and TAG in context.active_object

    def execute(self, context):
        try:
            rig.snap(context, context.active_object, self.mode, self.limb, self.keyframe)
        except (ValueError, RuntimeError) as error:
            return _error(context, error)
        return {'FINISHED'}


class REXTOOLS3_OT_humanoid_bake(bpy.types.Operator):
    bl_idname = 'rextools3.humanoid_bake'
    bl_label = 'Bake Humanoid Animation'
    bl_description = 'Bake visible limb motion to a copied action, retaining the source action'
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(items=MODES, default='IK')
    start: bpy.props.IntProperty(name='Start', default=1)
    end: bpy.props.IntProperty(name='End', default=250)
    fast: BoolProperty(name='Fast Solver', default=True, description='Use the fast pole fit instead of the legacy search')
    replace: BoolProperty(name='Replace Current Action', default=True,
                          description='Overwrite the current action instead of creating a new one')
    use_panel_range: BoolProperty(default=False, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _armature(context) and TAG in context.active_object

    def execute(self, context):
        obj = context.active_object
        settings = obj.rex_humanoid_settings
        start, end = (settings.start, settings.end) if self.use_panel_range else (self.start, self.end)
        if self.use_panel_range and settings.auto_range:
            start, end = action_range(context, obj)
        try:
            fast = settings.fast_bake if self.use_panel_range else self.fast
            replace = settings.replace_action if self.use_panel_range else self.replace
            result = rig.bake(context, obj, self.mode, start, end, fast, replace)
            settings.status = json.dumps(result)
            notify.success(('Replaced action: ' if result['replaced'] else 'Baked action: ') + result['action'])
        except (ValueError, RuntimeError) as error:
            return _error(context, error)
        return {'FINISHED'}
