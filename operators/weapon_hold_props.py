"""Per-armature weapon hold settings (Object.rex_weapon_hold)."""

import math

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, PointerProperty, StringProperty
from bpy.types import PropertyGroup


def _live(self, context):
    """Sliders update an existing hold straight away."""
    obj = self.id_data
    from ..core import weapon_hold as wh
    data = wh.read(obj)
    if not data:
        return
    from ..core import humanoid_rig as rig
    for slot in data:
        if getattr(obj.rex_weapon_hold, 'slot_' + slot).as_pointer() == self.as_pointer():
            wh.refresh(obj, rig.info(obj), slot)


def _angle(name, default, description):
    return FloatProperty(name=name, subtype='ANGLE', default=default, soft_min=-math.pi, soft_max=math.pi,
                         description=description, update=_live)


def _metres(name, default, description, soft=0.3):
    return FloatProperty(name=name, default=default, soft_min=-soft, soft_max=soft, precision=3, step=1,
                         subtype='DISTANCE', description=description, update=_live)


def _fraction(name, default, description):
    return FloatProperty(name=name, default=default, soft_min=0.0, soft_max=1.0, min=-0.5, max=1.5,
                         subtype='FACTOR', description=description, update=_live)


class WeaponHoldSlot(PropertyGroup):
    weapon: PointerProperty(name="Weapon", type=bpy.types.Object,
                            poll=lambda self, o: o.type in {'MESH', 'EMPTY'},
                            description="Weapon object; its mesh children come with it")
    bone: StringProperty(name="Weapon Bone",
                         description="Existing bone directly under root. Empty: create a new one")
    hold_type: EnumProperty(
        name="Hold", default='ONE',
        items=[('ONE', "One Hand", "The weapon follows the hand (sword, pistol, small hammer)"),
               ('TWO_HAND', "Two Hands, Hand Leads",
                "The weapon follows the main hand, the other hand follows the weapon (greatsword, big hammer)"),
               ('TWO_WEAPON', "Two Hands, Weapon Leads", "Move the weapon, both hands follow (rifle, shotgun)"),
               ('BOW', "Bow", "The bow follows the main hand, the other hand holds the string and can draw it")])
    flip: BoolProperty(name="Flip Tip", description="Swap which end of the weapon is the tip", update=_live)
    roll: _angle("Roll", 0.0, "Turn the weapon around its own axis")
    scale: FloatProperty(name="Size", default=1.0, min=0.01, soft_max=3.0, update=_live,
                         description="Size of the weapon relative to how it was")
    radius: _metres("Handle Radius", 0.03, "Thickness of the handle: how far the palm stays from the axis", 0.15)

    main_pos: _fraction("Position", 0.15, "Where the main hand holds: 0 = butt, 1 = tip")
    main_offset: _metres("Up / Down", 0.0, "Move the main hand off the axis (negative = below, for pistol grips)")
    main_side: _metres("Sideways", 0.0, "Move the main hand to the side of the weapon")
    main_twist: _angle("Twist", 0.0, "Turn the main hand around the weapon (90 = palm under it)")
    main_tilt: _angle("Tilt", 0.0, "Tip the main hand (90 = upright on a pistol grip)")
    main_curl: _fraction("Finger Curl", 0.6, "Close the main hand's fingers")

    off_pos: _fraction("Position", 0.55, "Where the second hand holds: 0 = butt, 1 = tip")
    off_offset: _metres("Up / Down", 0.0, "Move the second hand off the axis (negative = below)")
    off_side: _metres("Sideways", 0.0, "Move the second hand to the side of the weapon")
    off_twist: _angle("Twist", 0.0, "Turn the second hand around the weapon (90 = palm under it)")
    off_tilt: _angle("Tilt", 0.0, "Tip the second hand")
    off_curl: _fraction("Finger Curl", 0.6, "Close the second hand's fingers")

    draw_length: _metres("Draw Length", 0.3, "How far the string hand travels when Draw is 1", 1.0)


class WeaponHoldProperties(PropertyGroup):
    slot_r: PointerProperty(type=WeaponHoldSlot)
    slot_l: PointerProperty(type=WeaponHoldSlot)
    use_second: BoolProperty(name="Second Weapon",
                             description="Show weapon_l for dual wielding (or an arrow with a bow)")


def register():
    bpy.types.Object.rex_weapon_hold = PointerProperty(type=WeaponHoldProperties)


def unregister():
    del bpy.types.Object.rex_weapon_hold
