"""F-curve access that works for both legacy actions and Blender 4.4+/5.x layered actions.

Blender 5.0 removed ``Action.fcurves``: F-curves now live in a channelbag per action slot.
"""


def _get_slot(action, slot):
    if slot is not None:
        return slot
    slots = getattr(action, "slots", None)
    if slots and len(slots) == 1:
        return slots[0]
    return None


def get_fcurves(action, slot=None):
    """The F-curve collection of ``action`` for ``slot`` (or its only slot), or None."""
    if action is None:
        return None
    if hasattr(action, "fcurves"):
        return action.fcurves
    slot = _get_slot(action, slot)
    if slot is None:
        return None
    from bpy_extras import anim_utils
    channelbag = anim_utils.action_get_channelbag_for_slot(action, slot)
    return channelbag.fcurves if channelbag else None


def list_fcurves(action, slot=None):
    """Same as get_fcurves, but always a list (empty when nothing is found)."""
    fcurves = get_fcurves(action, slot)
    return list(fcurves) if fcurves is not None else []


def assigned_slot(anim_data):
    """The slot the animation data plays from its active action, or None."""
    return getattr(anim_data, "action_slot", None)


def matching_slot(action, slot):
    """The slot in ``action`` with the same identifier as ``slot`` (e.g. in a copied action)."""
    if slot is None or not hasattr(action, "slots"):
        return None
    for candidate in action.slots:
        if candidate.identifier == slot.identifier:
            return candidate
    return None
