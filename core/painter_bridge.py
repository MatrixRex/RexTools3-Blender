"""Substance 3D Painter bridge: mailbox, Painter plugin install, launching, mesh export.

Blender and the Painter plugin (assets/painter_plugin/rextools_painter_bridge.py)
talk through JSON files in a shared temp folder:

    <temp>/rextools_painter_bridge/inbox/<id>.json    Blender -> Painter jobs
    <temp>/rextools_painter_bridge/outbox/<id>.json   Painter -> Blender replies
    <temp>/rextools_painter_bridge/painter_alive.json heartbeat written by the plugin
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid

import bpy

MAILBOX = os.path.join(tempfile.gettempdir(), "rextools_painter_bridge")
INBOX = os.path.join(MAILBOX, "inbox")
OUTBOX = os.path.join(MAILBOX, "outbox")
HEARTBEAT = os.path.join(MAILBOX, "painter_alive.json")

PLUGIN_NAME = "rextools_painter_bridge.py"
PLUGIN_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "assets", "painter_plugin", PLUGIN_NAME)

ASSET_PROP = "rex_painter_asset"
DEFAULT_PAINTER_PATH = r"C:\Program Files\Adobe\Adobe Substance 3D Painter\Adobe Substance 3D Painter.exe"


# ---------------------------------------------------------------------------
# Preferences
# ---------------------------------------------------------------------------

def addon_prefs(context=None):
    context = context or bpy.context
    pkg = __package__ or ""
    if pkg.startswith("bl_ext."):
        name = ".".join(pkg.split(".")[:3])
    else:
        name = pkg.partition(".")[0] or "RexTools3"
    addon = context.preferences.addons.get(name)
    return addon.preferences if addon else None


def painter_exe(context=None):
    prefs = addon_prefs(context)
    path = getattr(prefs, "painter_path", "") if prefs else ""
    return bpy.path.abspath(path) if path else DEFAULT_PAINTER_PATH


# ---------------------------------------------------------------------------
# Painter plugin install
# ---------------------------------------------------------------------------

def _documents_dir():
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            # CSIDL_PERSONAL = 5, follows OneDrive / redirected Documents
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return buf.value
        except Exception:  # noqa: BLE001
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def plugin_target_path():
    return os.path.join(_documents_dir(), "Adobe", "Adobe Substance 3D Painter",
                        "python", "startup", PLUGIN_NAME)


_state_cache = {"key": None, "value": None}


def plugin_state():
    """'ok', 'outdated' or 'missing' for the plugin copy in Painter's startup folder."""
    target = plugin_target_path()
    try:
        t, s = os.stat(target), os.stat(PLUGIN_SRC)
    except OSError:
        return 'missing'
    key = (target, t.st_mtime, t.st_size, s.st_mtime, s.st_size)
    if _state_cache["key"] == key:
        return _state_cache["value"]
    try:
        with open(PLUGIN_SRC, "rb") as a, open(target, "rb") as b:
            value = 'ok' if a.read() == b.read() else 'outdated'
    except OSError:
        value = 'outdated'
    _state_cache.update(key=key, value=value)
    return value


def install_plugin():
    """Copy the plugin into Painter's startup folder. Returns the installed path."""
    target = plugin_target_path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(PLUGIN_SRC, "rb") as src:
        data = src.read()
    with open(target, "wb") as dst:
        dst.write(data)
    return target


# ---------------------------------------------------------------------------
# Painter process
# ---------------------------------------------------------------------------

def painter_running(exe):
    name = os.path.basename(exe)
    try:
        if sys.platform == "win32":
            info = subprocess.STARTUPINFO()
            info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            out = subprocess.check_output(
                ["tasklist", "/NH", "/FI", f"IMAGENAME eq {name}"],
                startupinfo=info).decode("utf-8", errors="ignore")
            return name.lower() in out.lower()
        out = subprocess.check_output(["pgrep", "-f", name]).decode("utf-8")
        return bool(out.strip())
    except Exception:  # noqa: BLE001
        return False


def plugin_alive(max_age=6.0):
    """True when the Painter plugin wrote its heartbeat recently."""
    try:
        with open(HEARTBEAT, "r", encoding="utf-8") as f:
            beat = json.load(f)
        return time.time() - float(beat.get("time", 0)) < max_age
    except Exception:  # noqa: BLE001
        return False


def launch_painter(exe):
    if sys.platform == "darwin" and exe.endswith(".app"):
        subprocess.Popen(["open", "-a", exe])
    else:
        subprocess.Popen([exe], cwd=os.path.dirname(exe) or None)


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

def write_job(kind, **data):
    """Drop a job in the inbox. Returns its id."""
    os.makedirs(INBOX, exist_ok=True)
    job_id = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    data.update(id=job_id, kind=kind)
    path = os.path.join(INBOX, f"{job_id}.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)
    return job_id


def read_replies():
    """Return and delete every reply in the outbox, oldest first."""
    try:
        names = sorted(n for n in os.listdir(OUTBOX) if n.endswith(".json"))
    except FileNotFoundError:
        return []
    replies = []
    for name in names:
        path = os.path.join(OUTBOX, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                replies.append(json.load(f))
        except Exception as e:  # noqa: BLE001
            print(f"[RexTools3] Painter bridge: unreadable reply {name}: {e}")
        try:
            os.remove(path)
        except OSError:
            pass
    return replies


def clear_stale_jobs():
    """Drop jobs Painter never picked up, so an old send doesn't replay later."""
    try:
        for name in os.listdir(INBOX):
            os.remove(os.path.join(INBOX, name))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Asset layout
# ---------------------------------------------------------------------------

def clean_asset_name(name):
    import re
    name = re.sub(r"\.\d{3,}$", "", name or "")
    return bpy.path.clean_name(name).strip("_") or "Asset"


def asset_of(obj):
    return obj.get(ASSET_PROP, "") if obj else ""


def work_root(props):
    """Absolute bridge folder, or None if it needs a saved .blend first."""
    raw = props.work_dir or "//Painter"
    if raw.startswith("//") and not bpy.data.filepath:
        return None
    return os.path.normpath(bpy.path.abspath(raw))


def asset_paths(root, asset):
    folder = os.path.join(root, asset)
    return {
        "dir": folder,
        "fbx": os.path.join(folder, f"{asset}.fbx"),
        "spp": os.path.join(folder, f"{asset}.spp"),
        "texture_dir": os.path.join(folder, "textures"),
        "source_dir": os.path.join(folder, "blender_textures"),
    }


def export_fbx(context, objects, filepath):
    """Export only `objects` to FBX for Painter, restoring the selection after."""
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    view_layer = context.view_layer
    old_active = view_layer.objects.active
    old_selected = [o for o in context.selected_objects]
    try:
        for o in old_selected:
            o.select_set(False)
        for o in objects:
            o.select_set(True)
        view_layer.objects.active = objects[0]
        bpy.ops.export_scene.fbx(
            filepath=filepath,
            use_selection=True,
            object_types={'MESH'},
            use_mesh_modifiers=True,
            mesh_smooth_type='FACE',
            add_leaf_bones=False,
            bake_anim=False,
            embed_textures=False,
            path_mode='AUTO',
        )
    finally:
        for o in context.selected_objects:
            o.select_set(False)
        for o in old_selected:
            if o.name in view_layer.objects:
                o.select_set(True)
        if old_active and old_active.name in view_layer.objects:
            view_layer.objects.active = old_active


def collect_textures(objects, source_dir):
    """{material name: {albedo|normal|roughness|metallic: path}} for the objects' materials."""
    from .marmoset_utils import find_material_textures
    os.makedirs(source_dir, exist_ok=True)
    found = {}
    for obj in objects:
        for slot in obj.material_slots:
            mat = slot.material
            if mat and mat.name not in found:
                maps = find_material_textures(mat, source_dir)
                if maps:
                    found[mat.name] = maps
    try:
        if not os.listdir(source_dir):
            os.rmdir(source_dir)
    except OSError:
        pass
    return found
