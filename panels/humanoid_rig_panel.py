"""Humanoid setup and per-limb animation controls."""

import json
import math
import textwrap
import bpy

from ..core.humanoid_map import TAG, BODY, LIMBS, LABELS, blend_key
from ..core.humanoid_rig import info
from ..core.humanoid_bake import action_range
from ..core.humanoid_shape_edit import active_pose_bone, shape_users
from ..ui.utils import draw_section, draw_call_to_action


def _summary(status):
    """Readable line for the stored JSON result (the JSON itself stays for scripts)."""
    try:
        data = json.loads(status)
    except ValueError:
        return status
    if isinstance(data, dict) and 'action' in data and 'max_position_error' in data:
        return (f"{'Replaced' if data.get('replaced') else 'Baked'} to {data['mode']}: '{data['action']}', frames {data['start']}-{data['end']}, "
                f"max error {data['max_position_error']:.4f} units / "
                f"{math.degrees(data['max_angle_error']):.2f} deg")
    if isinstance(data, dict) and 'bones_removed' in data:
        return (f"Controllers removed: {data['bones_removed']} bones, {data['keys_removed']} key curves"
                + (f", {data['shapes_kept']} hand-made shapes kept" if data['shapes_kept'] else ''))
    if isinstance(data, dict) and 'valid' in data:
        if data['valid']:
            return 'Bone map is valid' + (': ' + '; '.join(data['warnings']) if data['warnings'] else '')
        return 'Cannot build: ' + '; '.join(data['errors'])
    return status


class REXTOOLS3_PT_humanoid_rig(bpy.types.Panel):
    bl_label = 'Humanoid Controller Maker'
    bl_idname = 'REXTOOLS3_PT_humanoid_rig'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'RexTools3'
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'ARMATURE'

    def draw(self, context):
        obj = context.active_object
        settings = obj.rex_humanoid_settings
        layout = self.layout
        layout.enabled = obj.mode in {'OBJECT', 'POSE'}
        if TAG not in obj:
            col = draw_section(layout, 'Bone Mapping', icon='ARMATURE_DATA')
            col.operator('rextools3.humanoid_detect', icon='BONE_DATA')
            col.label(text='Review detected names before building')
            if settings.mapping:
                items = {item.role: item for item in settings.mapping}
                for label, roles in [('Body', BODY)] + [(key.replace('_', ' ').title(), roles)
                                                        for key, roles in LIMBS.items()]:
                    box = col.box()
                    box.label(text=label)
                    for role in roles:
                        item = items.get(role)
                        if item:
                            box.prop_search(item, 'bone', obj.data, 'bones', text=LABELS[role])
                    if label.startswith('Arm'):
                        limb = 'arm_' + label[-1].lower()
                        box.label(text='Fingers (curl with Y scale)', icon='HAND')
                        for index, finger in enumerate(settings.fingers):
                            if finger.limb == limb:
                                row = box.row(align=True)
                                row.prop_search(finger, 'bone', obj.data, 'bones', text='')
                                row.prop(finger, 'thumb', text='', icon='HAND', toggle=True)
                                row.operator('rextools3.humanoid_finger_remove', text='', icon='X').index = index
                        box.operator('rextools3.humanoid_finger_add', text='Add Finger Chain', icon='ADD').limb = limb
                col.prop(settings, 'align_controls')
                col.prop(settings, 'control_size')
                col.operator('rextools3.humanoid_build', text='Validate Mapping', icon='CHECKMARK').validate_only = True
                draw_call_to_action(col, 'rextools3.humanoid_build', 'Build Controllers', icon='CON_KINEMATIC')
        else:
            try:
                data = info(obj)
            except ValueError as error:
                layout.label(text=str(error), icon='ERROR')
                return
            col = draw_section(layout, 'IK / FK Controls', icon='CON_KINEMATIC')
            col.prop(settings, 'key_switches')
            for key in data['limbs']:
                box = col.box()
                box.label(text=key.replace('_', ' ').title())
                box.prop(obj, '["' + blend_key(key) + '"]', text='FK / IK', slider=True)
                row = box.row(align=True)
                for mode in ('FK', 'IK'):
                    op = row.operator('rextools3.humanoid_snap', text='Match to ' + mode)
                    op.mode, op.limb, op.keyframe = mode, key, settings.key_switches
            col.label(text='0 = FK, 1 = IK; blend shows both')
            for name in data['collections']:
                collection = obj.data.collections.get(name)
                if collection:
                    col.prop(collection, 'is_visible', text=name)
            hands = [(key, limb['fingers']) for key, limb in data['limbs'].items() if 'fingers' in limb]
            if hands:
                col = draw_section(layout, 'Hand Controllers', icon='HAND')
                for key, fingers in hands:
                    pb = obj.pose.bones.get(fingers['control'])
                    if pb is None:
                        continue
                    box = col.box()
                    box.label(text=key.replace('_', ' ').title() + ': ' + str(sum(len(c['bones']) for c in fingers['chains']))
                              + ' finger bones')
                    box.prop(pb, 'scale', index=1, text='Curl (1 = open, 0.2 = fist)', slider=True)
                    box.operator('rextools3.humanoid_flip_curl', text='Flip Curl Direction',
                                 icon='ARROW_LEFTRIGHT').limb = key
                col.label(text='Scale the finger controller bone in the viewport to curl')
            col = draw_section(layout, 'Bone Shape', icon='BONE_DATA')
            pb = active_pose_bone(obj) if obj.mode == 'POSE' else None
            if pb is None:
                col.label(text='Select a bone in Pose Mode')
            else:
                widget = pb.custom_shape
                col.label(text=pb.name + ': ' + (widget.name if widget else 'no shape'))
                col.operator('rextools3.humanoid_edit_shape', text='Edit Shape', icon='EDITMODE_HLT').unique = True
                users = shape_users(widget) if widget else 0
                if users > 1:
                    shared = col.operator('rextools3.humanoid_edit_shape', text=f'Edit Shared Shape ({users} bones)')
                    shared.unique = False
            col = draw_section(layout, 'Bake Animation', icon='ACTION')
            col.prop(settings, 'auto_range')
            if settings.auto_range:
                first, last = action_range(context, obj)
                col.label(text=f'Frames {first} to {last}' + ('' if obj.animation_data and obj.animation_data.action
                                                             else ' (scene range, no action)'))
            else:
                row = col.row(align=True)
                row.prop(settings, 'start')
                row.prop(settings, 'end')
            col.prop(settings, 'fast_bake')
            col.prop(settings, 'replace_action')
            col.label(text='Undo restores the old action' if settings.replace_action
                      else 'Creates a copy; source action retained')
            row = col.row(align=True)
            for mode in ('IK', 'FK'):
                op = row.operator('rextools3.humanoid_bake', text='Bake to ' + mode)
                op.mode, op.use_panel_range = mode, True
            col = draw_section(layout, 'Controllers', icon='CON_KINEMATIC')
            col.operator('rextools3.humanoid_remove', icon='TRASH')
            col.label(text='Removes controls and their keys, to build again')
        if settings.status:
            box = layout.box()
            for line in textwrap.wrap(_summary(settings.status), width=max(24, int(context.region.width / 7))):
                box.label(text=line)
