import json

from bpy.types import Panel

from ..core.motion import spec as specs
from ..operators.motion_engine_ops import stored_spec
from ..ui.utils import draw_call_to_action, draw_section


class REXTOOLS3_PT_MotionEngine(Panel):
    bl_label = "Motion Engine"
    bl_idname = "REXTOOLS3_PT_motion_engine"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RexTools3"
    bl_parent_id = "REXTOOLS3_PT_animation_tools"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'ARMATURE'

    def draw(self, context):
        layout = self.layout
        props = context.scene.rextools3_motion_props
        obj = context.active_object

        col = draw_section(layout, "Spec", icon='TEXT')
        col.row(align=True).prop(props, "source", expand=True)
        if props.source == 'TEXT':
            col.template_ID(props, "text", new="text.new", open="text.open")
        else:
            col.prop(props, "filepath", text="")
        row = col.row(align=True)
        row.prop(props, "example", text="")
        row.operator("rextools3.motion_load_example", text="Load", icon='IMPORT').example = props.example
        draw_call_to_action(layout, "rextools3.motion_generate", "Generate Motion", icon='PLAY')

        raw = stored_spec(obj)
        if raw is None:
            return
        action = obj.animation_data.action
        if props.synced != action.name or len(props.beats) != len(raw.get('beats', [])):
            layout.operator("rextools3.motion_sync", icon='FILE_REFRESH')
            return

        col = draw_section(layout, "Beats", icon='KEYFRAME')
        for item in props.beats:
            box = col.box()
            head = box.row(align=True)
            head.label(text=item.pose, icon='LOCKED' if item.locked else 'POSE_HLT')
            head.label(text=item.role)
            row = box.row(align=True)
            sub = row.row(align=True)
            sub.enabled = not item.locked or not item.pose.partition(':')[2]
            sub.prop(item, "frame", text="F")
            row.prop(item, "hold", text="Hold")
            row = box.row(align=True)
            row.prop(item, "amount", text="Amount", slider=True)
            row.prop(item, "ease", text="")

        col = draw_section(layout, "Physics & Toon", icon='PHYSICS')
        col.prop(props, "gravity_scale", slider=True)
        col.prop(props, "squash_stretch", slider=True)
        col.prop(props, "exaggeration", slider=True)
        col.prop(props, "overshoot", slider=True)

        row = layout.row(align=True)
        row.prop(props, "auto_rebake", toggle=True, icon='FILE_REFRESH')
        row.operator("rextools3.motion_rebake", text="Re-bake", icon='ANIM')
        layout.operator("rextools3.motion_edit_spec", icon='COPYDOWN')

        qc = action.get(specs.QC_PROP)
        if qc:
            try:
                report = json.loads(qc)
            except ValueError:
                return
            col = draw_section(layout, "QC", icon='CHECKMARK' if report.get('ok') else 'ERROR')
            col.label(text=f"Foot slide {report.get('foot_slide_cm', 0)} cm, COM {report.get('com_offset_cm', 0)} cm")
            air = report.get('air')
            if air:
                col.label(text=f"Air {air['frames']} f, apex {air['apex_cm']} cm")
            for issue in report.get('issues', [])[:6]:
                col.label(text=issue, icon='ERROR')
