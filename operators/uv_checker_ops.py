import bpy
from bpy.props import EnumProperty
from bpy.types import Operator

from ..core import notify, uv_checker


class REXTOOLS3_OT_uv_checker_toggle(Operator):
    """Preview a UV checker grid on the selected meshes with a viewport-only Geometry Nodes modifier. Run again to remove it"""
    bl_idname = "rextools3.uv_checker_toggle"
    bl_label = "UV Checker"
    bl_options = {'REGISTER', 'UNDO'}

    pattern: EnumProperty(
        name="Pattern",
        items=[
            ('COLOR_GRID', "Color Grid", "Colored checker with letters and numbers"),
            ('UV_GRID', "UV Grid", "Black and white checker with color crosses"),
        ],
        default='COLOR_GRID',
    )
    resolution: EnumProperty(
        name="Resolution",
        items=[
            ('512', "512", ""),
            ('1024', "1024", ""),
            ('2048', "2048", ""),
            ('4096', "4096", ""),
        ],
        default='1024',
    )

    @classmethod
    def poll(cls, context):
        if uv_checker.any_applied(context.scene):
            return True
        return any(o.type == 'MESH' for o in context.selected_objects) or (
            context.active_object is not None and context.active_object.type == 'MESH'
        )

    def execute(self, context):
        scene = context.scene
        space = context.space_data
        shading = space.shading if space and space.type == 'VIEW_3D' else None

        if uv_checker.any_applied(scene):
            count = 0
            for obj in scene.objects:
                if uv_checker.remove(obj):
                    count += 1
            uv_checker.restore_solid_color(scene, shading)
            uv_checker.cleanup_unused()
            notify.info(f"UV Checker off ({count} object{'s' if count != 1 else ''})")
            return {'FINISHED'}

        targets = {o for o in context.selected_objects if o.type == 'MESH'}
        if context.active_object and context.active_object.type == 'MESH':
            targets.add(context.active_object)
        targets = [o for o in targets if o.library is None]
        if not targets:
            notify.warning("No editable mesh selected")
            return {'CANCELLED'}

        mat = uv_checker.get_checker_material(self.pattern, int(self.resolution))
        node_group = uv_checker.get_node_group(mat)
        for obj in targets:
            uv_checker.apply(obj, node_group)
        if shading is not None:
            uv_checker.set_solid_texture(scene, shading)
        notify.success(f"UV Checker on ({len(targets)} object{'s' if len(targets) != 1 else ''})")
        return {'FINISHED'}
