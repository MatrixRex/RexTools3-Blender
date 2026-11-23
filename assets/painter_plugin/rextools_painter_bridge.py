"""RexTools3 Blender bridge for Adobe Substance 3D Painter.

Installed into Painter's python/startup folder by the RexTools3 Blender add-on.
Blender drops JSON jobs into a shared mailbox folder; this plugin picks them up
on Painter's main thread and answers in the outbox folder.

Jobs only carry data (paths, names, settings). The plugin never runs code
received from the mailbox.
"""

BRIDGE_VERSION = "1"

import json
import os
import tempfile
import time
import traceback
import uuid

from PySide6 import QtCore, QtGui, QtWidgets

import substance_painter.event as sp_event
import substance_painter.export as sp_export
import substance_painter.layerstack as sp_layers
import substance_painter.logging as sp_log
import substance_painter.project as sp_project
import substance_painter.resource as sp_resource
import substance_painter.textureset as sp_textureset
import substance_painter.ui as sp_ui

MAILBOX = os.path.join(tempfile.gettempdir(), "rextools_painter_bridge")
INBOX = os.path.join(MAILBOX, "inbox")
OUTBOX = os.path.join(MAILBOX, "outbox")
HEARTBEAT = os.path.join(MAILBOX, "painter_alive.json")
META_CONTEXT = "rextools_bridge"
EXPORT_PRESET_NAME = "PBR Metallic Roughness"
BUSY_TIMEOUT = 600.0

_state = {
    "timer": None,
    "action": None,
    "button": None,
    "busy_since": 0.0,
    "last_beat": 0.0,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _norm_path(path):
    return os.path.normcase(os.path.normpath(path)) if path else ""


def _norm_name(name):
    return "".join(c for c in (name or "").lower() if c.isalnum())


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def _log(message, ok=True):
    (sp_log.info if ok else sp_log.warning)(f"[RexTools Bridge] {message}")


def _done(job, ok, message, **extra):
    """Answer a job in the outbox and free the queue."""
    _state["busy_since"] = 0.0
    data = {
        "id": job.get("id") or uuid.uuid4().hex,
        "kind": job.get("kind", ""),
        "asset": job.get("asset", ""),
        "ok": bool(ok),
        "message": message,
        "time": time.time(),
    }
    data.update(extra)
    try:
        _write_json(os.path.join(OUTBOX, f"{data['id']}.json"), data)
    except Exception as e:  # noqa: BLE001
        _log(f"Could not write reply: {e}", ok=False)
    _log(message, ok)


def _fail(job, err):
    _log(traceback.format_exc(), ok=False)
    _done(job, False, f"Painter error: {err}")


def _guard(job, fn):
    """Wrap a deferred callback so any exception still answers the job."""
    def run(*_args):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            _fail(job, e)
    return run


def _when_editing(job, fn):
    """Run fn once the project is open, editable and Painter is idle."""
    call = _guard(job, fn)
    if sp_project.is_open() and sp_project.is_in_edition_state():
        sp_project.execute_when_not_busy(call)
        return

    def on_entered(_evt):
        sp_event.DISPATCHER.disconnect(sp_event.ProjectEditionEntered, on_entered)
        sp_project.execute_when_not_busy(call)

    sp_event.DISPATCHER.connect_strong(sp_event.ProjectEditionEntered, on_entered)


def _store_meta(job):
    sp_project.Metadata(META_CONTEXT).set("bridge", {
        "asset": job.get("asset", ""),
        "texture_dir": job.get("texture_dir", ""),
        "file_format": job.get("file_format", "png"),
        "version": BRIDGE_VERSION,
    })


def _read_meta():
    try:
        meta = sp_project.Metadata(META_CONTEXT).get("bridge")
        return meta if isinstance(meta, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _save_then(job, message, **extra):
    def save():
        sp_project.save()
        _done(job, True, message, **extra)
    sp_project.execute_when_not_busy(_guard(job, save))


# ---------------------------------------------------------------------------
# Project open / create / reload
# ---------------------------------------------------------------------------

def _open_bridge_project(job, then):
    """Make the job's .spp the open project, then call `then`.

    Returns False (and answers the job) when another project with unsaved
    changes is open, so the user's work is never discarded.
    """
    spp = job["spp"]
    if sp_project.is_open():
        current = sp_project.file_path()
        if current and _norm_path(current) == _norm_path(spp):
            _when_editing(job, then)
            return True
        if sp_project.needs_saving():
            _done(job, False,
                  f"Painter has unsaved changes in '{sp_project.name()}'. "
                  "Save or close it, then try again.")
            return False
        sp_project.close()
    if not os.path.isfile(spp):
        return None
    sp_project.open(spp)
    _when_editing(job, then)
    return True


def _job_send(job):
    fbx = job["fbx"]
    if not os.path.isfile(fbx):
        _done(job, False, f"Mesh file not found: {fbx}")
        return
    opened = _open_bridge_project(job, lambda: _reload_mesh(job))
    if opened is None:
        _create_project(job)


def _create_project(job):
    settings = sp_project.Settings(
        normal_map_format=sp_project.NormalMapFormat.OpenGL,
        default_texture_resolution=int(job.get("resolution", 2048)),
        import_cameras=False,
        export_path=job.get("texture_dir") or None,
        default_save_path=os.path.dirname(job["spp"]),
    )
    template = job.get("template") or None
    if template and not os.path.isfile(template):
        _log(f"Template not found, using Painter's default: {template}", ok=False)
        template = None
    sp_project.create(mesh_file_path=job["fbx"], template_file_path=template, settings=settings)
    _when_editing(job, lambda: _after_create(job))


def _after_create(job):
    _store_meta(job)
    added = _import_blender_textures(job.get("textures") or {})

    def save():
        os.makedirs(os.path.dirname(job["spp"]), exist_ok=True)
        sp_project.save_as(job["spp"])
        extra = f", {added} texture set(s) got your Blender textures" if added else ""
        _done(job, True, f"Created Painter project '{job.get('asset')}'{extra}")

    sp_project.execute_when_not_busy(_guard(job, save))


def _reload_mesh(job):
    def on_status(status):
        try:
            if status == sp_project.ReloadMeshStatus.SUCCESS:
                _store_meta(job)
                _save_then(job, f"Updated the mesh of '{job.get('asset')}'")
            else:
                _done(job, False, "Painter could not reload the mesh. See Painter's log.")
        except Exception as e:  # noqa: BLE001
            _fail(job, e)

    settings = sp_project.MeshReloadingSettings(import_cameras=False, preserve_strokes=True)
    sp_project.reload_mesh(job["fbx"], settings, on_status)


_CHANNELS = {
    "albedo": "BaseColor",
    "normal": "Normal",
    "roughness": "Roughness",
    "metallic": "Metallic",
}


def _import_blender_textures(textures):
    """Put the textures Blender sent into a fill layer at the bottom of each stack."""
    if not textures:
        return 0
    by_name = {_norm_name(k): v for k, v in textures.items()}
    added = 0
    for ts in sp_textureset.all_texture_sets():
        maps = by_name.get(_norm_name(ts.name))
        if not maps:
            continue
        stack = ts.get_stack()
        wanted = {}
        for key, path in maps.items():
            ch_name = _CHANNELS.get(key)
            if not ch_name or not path or not os.path.isfile(path):
                continue
            channel = getattr(sp_textureset.ChannelType, ch_name)
            if stack.has_channel(channel):
                wanted[channel] = path
        if not wanted:
            continue

        sources = {}
        for channel, path in wanted.items():
            res = sp_resource.import_project_resource(path, sp_resource.Usage.TEXTURE)
            sources[channel] = res.identifier()

        with sp_layers.ScopedModification("RexTools: Blender textures"):
            roots = sp_layers.get_root_layer_nodes(stack)
            if roots:
                pos = sp_layers.InsertPosition.below_node(roots[-1])
            else:
                pos = sp_layers.InsertPosition.from_textureset_stack(stack)
            fill = sp_layers.insert_fill(pos)
            fill.set_name("Blender Textures")
            fill.active_channels = set(sources)
            for channel, res_id in sources.items():
                fill.set_source(channel, res_id)
        added += 1
    return added


# ---------------------------------------------------------------------------
# Texture export
# ---------------------------------------------------------------------------

def _export_preset_url():
    for preset in sp_export.list_resource_export_presets():
        if preset.resource_id.name == EXPORT_PRESET_NAME:
            return preset.resource_id.url()
    return sp_resource.ResourceID(context="starter_assets", name=EXPORT_PRESET_NAME).url()


def _channel_names(stack):
    names = []
    for channel in stack.all_channels():
        names.append(getattr(channel, "name", str(channel)).split(".")[-1])
    return names


def _export_textures(job):
    out_dir = job.get("texture_dir")
    if not out_dir:
        _done(job, False, "No texture folder set for this project.")
        return
    os.makedirs(out_dir, exist_ok=True)
    texture_sets = sp_textureset.all_texture_sets()
    config = {
        "exportShaderParams": False,
        "exportPath": out_dir,
        "defaultExportPreset": _export_preset_url(),
        "exportList": [{"rootPath": ts.name} for ts in texture_sets],
        "exportParameters": [{
            "parameters": {
                "fileFormat": job.get("file_format", "png"),
                "bitDepth": "8",
                "dithering": True,
                "paddingAlgorithm": "infinite",
            }
        }],
    }
    result = sp_export.export_project_textures(config)
    if result.status == sp_export.ExportStatus.Cancelled:
        _done(job, False, "Texture export was cancelled in Painter.")
        return

    textures = {}
    for key, files in result.textures.items():
        ts_name = key[0] if isinstance(key, (tuple, list)) else str(key)
        textures.setdefault(ts_name, []).extend(files)
    channels = {ts.name: _channel_names(ts.get_stack()) for ts in texture_sets}
    count = sum(len(v) for v in textures.values())
    warn = "" if result.status == sp_export.ExportStatus.Success else f" ({result.message})"
    _done(job, count > 0, f"Exported {count} texture(s) from Painter{warn}",
          textures=textures, channels=channels, texture_dir=out_dir)


def _job_export(job):
    opened = _open_bridge_project(job, lambda: _export_textures(job))
    if opened is None:
        _done(job, False, "This asset has no Painter project yet. Send it to Painter first.")


_HANDLERS = {
    "send": _job_send,
    "export": _job_export,
}


# ---------------------------------------------------------------------------
# "Send to Blender" from inside Painter
# ---------------------------------------------------------------------------

def _send_to_blender():
    if not sp_project.is_open():
        QtWidgets.QMessageBox.information(None, "RexTools Bridge", "Open a project first.")
        return
    meta = _read_meta()
    if not meta:
        QtWidgets.QMessageBox.information(
            None, "RexTools Bridge",
            "This project wasn't sent from Blender, so there's no object to send textures back to.")
        return
    if _state["busy_since"]:
        QtWidgets.QMessageBox.information(None, "RexTools Bridge", "The bridge is busy, try again in a moment.")
        return
    job = {
        "id": uuid.uuid4().hex,
        "kind": "export",
        "asset": meta.get("asset", ""),
        "texture_dir": meta.get("texture_dir", ""),
        "file_format": meta.get("file_format", "png"),
        "spp": sp_project.file_path() or "",
        "from_painter": True,
    }
    _state["busy_since"] = time.time()
    sp_project.execute_when_not_busy(_guard(job, lambda: _export_textures(job)))


# ---------------------------------------------------------------------------
# Mailbox polling
# ---------------------------------------------------------------------------

def _heartbeat():
    now = time.time()
    if now - _state["last_beat"] < 2.0:
        return
    _state["last_beat"] = now
    try:
        _write_json(HEARTBEAT, {"time": now, "version": BRIDGE_VERSION, "pid": os.getpid()})
    except Exception:  # noqa: BLE001
        pass


def _poll():
    _heartbeat()
    busy = _state["busy_since"]
    if busy:
        if time.time() - busy < BUSY_TIMEOUT:
            return
        _log("Previous job never finished, unlocking the queue.", ok=False)
        _state["busy_since"] = 0.0
    try:
        names = sorted(n for n in os.listdir(INBOX) if n.endswith(".json"))
    except FileNotFoundError:
        return
    if not names:
        return
    path = os.path.join(INBOX, names[0])
    try:
        with open(path, "r", encoding="utf-8") as f:
            job = json.load(f)
    except Exception as e:  # noqa: BLE001
        _log(f"Skipping unreadable job {names[0]}: {e}", ok=False)
        job = None
    try:
        os.remove(path)
    except OSError:
        pass
    if not isinstance(job, dict):
        return

    handler = _HANDLERS.get(job.get("kind"))
    if handler is None:
        _done(job, False, f"Unknown job kind: {job.get('kind')}")
        return
    _state["busy_since"] = time.time()
    try:
        handler(job)
    except Exception as e:  # noqa: BLE001
        _fail(job, e)


# ---------------------------------------------------------------------------
# Plugin entry points
# ---------------------------------------------------------------------------

def start_plugin():
    os.makedirs(INBOX, exist_ok=True)
    os.makedirs(OUTBOX, exist_ok=True)

    action = QtGui.QAction("Send Textures to Blender")
    action.triggered.connect(_send_to_blender)
    sp_ui.add_action(sp_ui.ApplicationMenu.File, action)
    _state["action"] = action

    button = QtWidgets.QToolButton()
    button.setText("To Blender")
    button.setToolTip("Export this project's textures and load them on the Blender object")
    button.clicked.connect(_send_to_blender)
    sp_ui.add_plugins_toolbar_widget(button)
    _state["button"] = button

    timer = QtCore.QTimer()
    timer.setInterval(500)
    timer.timeout.connect(_poll)
    timer.start()
    _state["timer"] = timer
    _log(f"Started (v{BRIDGE_VERSION}), mailbox: {MAILBOX}")


def close_plugin():
    timer = _state.get("timer")
    if timer:
        timer.stop()
    for key in ("action", "button"):
        element = _state.get(key)
        if element is not None:
            try:
                sp_ui.delete_ui_element(element)
            except Exception:  # noqa: BLE001
                pass
    _state.update(timer=None, action=None, button=None, busy_since=0.0)
    try:
        os.remove(HEARTBEAT)
    except OSError:
        pass


if __name__ == "__main__":
    start_plugin()
