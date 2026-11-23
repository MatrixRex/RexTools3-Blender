import bpy
from bpy.types import Operator

from ..core import notify
from ..core.uv_pack import api
from ..core.uv_pack.blender_bridge import UVPackSession
from ..core.uv_pack.settings import PackSettings


def settings_from_props(props) -> PackSettings:
    return PackSettings(
        texture_size=int(props.texture_size),
        mips_protected=props.mips_protected,
        padding_override=props.padding_override,
        min_coverage=props.min_coverage,
        rotation=props.rotation,
        normalize_density=props.normalize_density,
        stack_duplicates=props.stack_duplicates,
        time_budget=props.time_budget,
        seed=props.seed,
    )


def _worst_islands(result, limit=10):
    """Islands to show the user after a failed pack: the long ones, then the biggest bounding-box waste."""
    picked = list(result.diagnosis.too_long[:limit])
    for w in result.diagnosis.waste:
        if len(picked) >= limit:
            break
        if w.index not in picked:
            picked.append(w.index)
    return picked


class REXTOOLS3_OT_uv_pack(Operator):
    """Pack the UV islands of the selected meshes into one texture-size-aware atlas"""
    bl_idname = "rextools3.uv_pack"
    bl_label = "Pack UVs"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if context.mode == 'EDIT_MESH':
            return True
        return any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        settings = settings_from_props(context.scene.rex_uv_pack_props)
        session = UVPackSession(context)
        try:
            session.open()
            if not session.islands:
                notify.warning("No UV islands to pack (needs a UV map and, in Edit Mode, selected faces)")
                return {'CANCELLED'}
            try:
                result = api.pack(session.islands, settings)
            except RuntimeError as e:
                notify.error(f"Pack failed: {e}")
                return {'CANCELLED'}

            if result.ok:
                session.apply(result.transforms)
                msg = (f"Packed {result.island_count} islands - {result.coverage:.0%} coverage, "
                       f"{settings.texture_size} px")
                notify.success(msg)
                self.report({'INFO'}, f"{msg} ({result.iterations} iterations, {result.seconds:.1f}s)")
                return {'FINISHED'}

            summary = result.diagnosis.summary
            notify.error(f"Pack failed: {result.coverage:.0%} < {settings.min_coverage:.0%}. {summary}")
            self.report({'WARNING'}, f"Pack failed: {result.coverage:.0%} coverage, needs {settings.min_coverage:.0%}. {summary}")
            if session.edit_mode:
                session.select_islands(_worst_islands(result))
                return {'FINISHED'}
            return {'CANCELLED'}
        finally:
            session.close()
