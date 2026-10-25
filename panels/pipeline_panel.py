"""Artex panel: Studio Link status (the standalone studio sends approved images here) and a launcher."""
import bpy
from bpy.types import Panel

from ..core import studio_link
from ..ui.utils import draw_section


def _draw(self, context):
    layout = self.layout
    col = layout.column()
    col.scale_y = 1.4
    col.operator("rextools3.studio_launch", icon='WORLD')

    col = draw_section(layout, "Studio Link", icon='LINKED' if studio_link.running() else 'UNLINKED')
    if studio_link.running():
        col.label(text=f"Listening on 127.0.0.1:{studio_link.STATE['port']}", icon='CHECKMARK')
        col.label(text="Artex can send images here")
        col.operator("rextools3.studio_link_toggle", text="Stop Studio Link", icon='PAUSE')
    else:
        col.label(text="Off: Artex cannot send models", icon='ERROR')
        col.operator("rextools3.studio_link_toggle", text="Start Studio Link", icon='PLAY')

    received = studio_link.STATE.get("received") or []
    if received:
        col = draw_section(layout, f"Received ({len(received)})", icon='IMAGE_DATA')
        for name in reversed(received[-8:]):
            col.label(text=name, icon='EXPORT')
        col.label(text="Loaded as AI 3D Studio input: press Generate", icon='INFO')


class REXTOOLS3_PT_pipeline(Panel):
    bl_label = "Artex"
    bl_idname = "VIEW3D_PT_rextools3_pipeline"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Pipeline"
    draw = _draw
