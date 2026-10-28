"""Artex (standalone app) from Blender: the Studio Link receiver and a button to open the app."""
import os
import subprocess
import webbrowser
import bpy
from bpy.types import Operator

from ..core import notify, studio_link

STUDIO_URL = "http://127.0.0.1:5360/"


def studio_launcher() -> str:
    """The launcher the Artex desktop shortcut runs (pnpm shortcut installs it)."""
    return os.path.join(os.environ.get("LOCALAPPDATA", ""), "AssetStudio", "AssetStudio.vbs")


class REXTOOLS3_OT_studio_link_toggle(Operator):
    """Start or stop Studio Link: lets Artex send approved images to AI 3D Studio"""
    bl_idname = "rextools3.studio_link_toggle"
    bl_label = "Studio Link"

    def execute(self, context):
        if studio_link.running():
            studio_link.stop()
            notify.info("Studio Link stopped")
        elif studio_link.start():
            notify.success(f"Studio Link on 127.0.0.1:{studio_link.STATE['port']}")
        else:
            notify.error(f"Port {studio_link.DEFAULT_PORT} is in use")
            return {'CANCELLED'}
        return {'FINISHED'}


class REXTOOLS3_OT_studio_launch(Operator):
    """Open the Artex app (starts it if it is not running)"""
    bl_idname = "rextools3.studio_launch"
    bl_label = "Open Artex"

    def execute(self, context):
        launcher = studio_launcher()
        if os.path.isfile(launcher):
            subprocess.Popen(["wscript.exe", launcher], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            webbrowser.open(STUDIO_URL)
        return {'FINISHED'}


def _autostart():
    # Studio Link runs whenever Blender does, so the studio can always reach AI 3D Studio.
    if not studio_link.running():
        studio_link.start()
    return None


def register():
    # Persistent: opening Blender on a .blend loads the file before the timer fires, and a load drops other timers.
    bpy.app.timers.register(_autostart, first_interval=1.0, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_autostart):
        bpy.app.timers.unregister(_autostart)
    studio_link.stop()
