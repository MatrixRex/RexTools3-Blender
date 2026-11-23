import bpy
from bpy.types import Operator

# Solid settings before Flat View was turned on, keyed by the 3D view space
_previous = {}

FLAT_SETTINGS = {
    "type": 'SOLID',
    "light": 'FLAT',
    "color_type": 'TEXTURE',
    "show_cavity": False,
    "show_object_outline": False,
}

DEFAULT_RESTORE = {
    "light": 'STUDIO',
    "color_type": 'MATERIAL',
    "show_cavity": False,
    "show_object_outline": True,
}


def is_flat_view(shading):
    return all(getattr(shading, k) == v for k, v in FLAT_SETTINGS.items())


class REXTOOLS3_OT_flat_view_toggle(Operator):
    """Solid shading with flat lighting and textures, no cavity or outline. Run again to go back"""
    bl_idname = "rextools3.flat_view_toggle"
    bl_label = "Flat View"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return context.space_data is not None and context.space_data.type == 'VIEW_3D'

    def execute(self, context):
        space = context.space_data
        shading = space.shading
        key = space.as_pointer()

        if is_flat_view(shading):
            for k, v in _previous.pop(key, DEFAULT_RESTORE).items():
                try:
                    setattr(shading, k, v)
                except TypeError:
                    pass
            return {'FINISHED'}

        _previous[key] = {k: getattr(shading, k) for k in FLAT_SETTINGS}
        for k, v in FLAT_SETTINGS.items():
            setattr(shading, k, v)
        return {'FINISHED'}
