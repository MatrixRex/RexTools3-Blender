from bpy.types import Panel

from ..core import weapon_hold as wh

_HOLD_NAMES = {'ONE': "One Hand", 'TWO_HAND': "Two Hands, Hand Leads",
               'TWO_WEAPON': "Two Hands, Weapon Leads", 'BOW': "Bow"}


class REXTOOLS3_PT_WeaponHold(Panel):
    bl_label = "Weapon Hold"
    bl_idname = "REXTOOLS3_PT_weapon_hold"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RexTools3"
    bl_context = "posemode"
    bl_parent_id = "REXTOOLS3_PT_animation_tools"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        if obj is None or obj.type != 'ARMATURE':
            layout.label(text="Please select an armature", icon='ERROR')
            return
        data = wh.read(obj)
        props = obj.rex_weapon_hold
        self._slot(layout, obj, props.slot_r, 'r', data.get('r'))
        layout.prop(props, "use_second")
        if props.use_second or 'l' in data:
            self._slot(layout, obj, props.slot_l, 'l', data.get('l'))

    def _slot(self, layout, obj, s, slot, record):
        box = layout.box()
        box.label(text=f"weapon_{slot} ({'right' if slot == 'r' else 'left'} hand leads)", icon='BONE_DATA')
        if record is None:
            box.prop(s, "weapon")
            box.prop_search(s, "bone", obj.data, "bones", text="Bone")
            if not s.bone:
                box.label(text=f"New bone weapon_{slot} under root", icon='ADD')
            box.prop(s, "hold_type")
            row = box.row(align=True)
            row.prop(s, "flip", toggle=True)
            row.prop(s, "scale")
            col = box.column()
            col.scale_y = 1.2
            col.operator("rextools3.weapon_hold_setup", icon='PLAY').slot = slot
            return

        hold = record['type']
        box.label(text=_HOLD_NAMES[hold], icon='CHECKMARK')
        col = box.column(align=True)
        row = col.row(align=True)
        row.prop(s, "flip", toggle=True)
        row.prop(s, "roll")
        col.prop(s, "scale")
        col.prop(s, "radius")
        self._hand(box, s, "Main Hand", "main_")
        if hold != 'ONE':
            self._hand(box, s, "Second Hand", "off_")
        if hold == 'BOW':
            box.prop(s, "draw_length")

        col = box.column(align=True)
        col.label(text="Animate (right-click to key)", icon='KEYFRAME')
        for prefix, label in (('rex_hold_', "Hands On Weapon"), ('rex_draw_', "Draw"),
                              ('rex_swap_', "Other Hand"), ('rex_holster_', "Holstered")):
            if prefix + slot in obj:
                col.prop(obj, f'["{prefix}{slot}"]', text=label, slider=True)
        box.label(text=f"Move {record['control']} to pose the weapon", icon='INFO')
        box.operator("rextools3.weapon_hold_remove", icon='TRASH').slot = slot

    @staticmethod
    def _hand(box, s, title, prefix):
        col = box.column(align=True)
        col.label(text=title, icon='VIEW_PAN')
        for name in ('pos', 'offset', 'side', 'twist', 'tilt', 'curl'):
            col.prop(s, prefix + name)
