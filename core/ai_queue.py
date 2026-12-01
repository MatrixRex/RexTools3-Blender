"""Provider-neutral AI task queue: worker dispatch, main-thread timer, status-bar progress, cache folder.

Shared by every AI 3D provider (Meshy, Tripo). Workers are plain callables
``worker(task, *args)`` that update the task dict; this module imports finished
results into Blender on the main thread.
"""
import os
import time
import tempfile
import threading
import bpy

from . import notify
from . import meshy_io

_replace_or_import_mesh = meshy_io._replace_or_import_mesh

# Callables run (on the main thread) after a task finishes importing, e.g. to refresh a credit balance.
CREDIT_REFRESHERS = []

# Thread-safe global state for background task tracking
TASK_STATE = {
    "thread": None,
    "cancelled": False,
    "finished": False,
    "error": None,
    "task_id": "",
    "task_type": "",
    "progress": 0,
    "status_message": "Idle",
    "result_filepath": "",
    "temp_files": [],
    "target_obj_name": "",
    "pipeline_stage": 1,
}

_TIMER_REGISTERED = False

MAX_CONCURRENT_TASKS = 2

# Thread-safe global task queue
TASK_QUEUE = []


def _clean_task_temp_files(task):
    """Remove any temporary files tracked for a specific task."""
    for fpath in task.get("temp_files", []):
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
            except Exception:
                pass
    task["temp_files"].clear()


def _dispatch_task_queue():
    """Start worker threads for QUEUED tasks up to MAX_CONCURRENT_TASKS."""
    running_count = len([t for t in TASK_QUEUE if t.get("status") == "RUNNING"])
    for task in TASK_QUEUE:
        if running_count >= MAX_CONCURRENT_TASKS:
            break
        if task.get("status") == "QUEUED":
            task["status"] = "RUNNING"
            task["status_message"] = "Starting..."
            running_count += 1
            t = threading.Thread(
                target=task["worker_target"],
                args=(task, *task["worker_args"]),
                daemon=True
            )
            task["thread"] = t
            t.start()


def _queue_task(title: str, task_type: str, worker_target, worker_args, target_obj_name="", replace_selected=True, temp_files=None,
                result_name="", has_texture: bool = False):
    """Enqueue a new task and dispatch worker threads if slots are available."""
    global _TIMER_REGISTERED
    task_id = f"task_{int(time.time() * 1000)}_{len(TASK_QUEUE)}"
    task = {
        "id": task_id,
        "title": title,
        "task_type": task_type,
        "status": "QUEUED",
        "progress": 0,
        "status_message": "Queued...",
        "meshy_task_id": "",
        "target_obj_name": target_obj_name,
        "replace_selected": replace_selected,
        "result_name": result_name,
        "has_texture": bool(has_texture),
        "result_filepath": "",
        "temp_files": list(temp_files or []),
        "error": None,
        "worker_target": worker_target,
        "worker_args": worker_args,
        "thread": None,
        "created_at": time.time(),
        "imported": False,
        "reported": False,
        "cleaned": False,
    }
    TASK_QUEUE.append(task)
    _dispatch_task_queue()
    _set_statusbar_active(True)

    props = getattr(bpy.context.scene, "rex_meshy_props", None)
    _sync_task_queue_items(props)

    if not _TIMER_REGISTERED:
        _TIMER_REGISTERED = True
        bpy.app.timers.register(_meshy_task_timer, first_interval=0.5)

    return task


def _cancel_task_by_id(task_id: str):
    """Cancel a specific task in the queue."""
    for task in TASK_QUEUE:
        if task.get("id") == task_id or task.get("meshy_task_id") == task_id:
            task["status"] = "CANCELLED"
            task["status_message"] = "Cancelled"
            _clean_task_temp_files(task)
            break
    props = getattr(bpy.context.scene, "rex_meshy_props", None)
    _sync_task_queue_items(props)
    _redraw_all_areas()


def _set_statusbar_active(active: bool):
    """Install or remove the progress bar in the center notification slot of all workspaces."""
    try:
        cb = _draw_meshy_status_middle if active else None
        for ws in bpy.data.workspaces:
            ws.status_text_set(cb)
    except Exception:
        pass

def _get_cache_dir(context=None) -> str:
    """
    Helper to retrieve or create the Meshy cache folder.
    Prioritizes a local cache folder ('rextools_meshy') alongside the saved .blend file.
    Falls back to preferences custom directory or system temp folder if .blend is unsaved.
    """
    addon_name = ".".join(__package__.split(".")[:3]) if __package__ and __package__.startswith("bl_ext.") else (__package__.partition('.')[0] if __package__ else "RexTools3")
    prefs = bpy.context.preferences.addons.get(addon_name)
    if not prefs:
        for name, entry in bpy.context.preferences.addons.items():
            if "RexTools" in name:
                prefs = entry
                break

    use_local = True
    custom_dir = ""
    if prefs and hasattr(prefs, "preferences"):
        use_local = getattr(prefs.preferences, "meshy_use_local_cache", True)
        custom_dir = getattr(prefs.preferences, "meshy_cache_dir", "").strip()

    if not custom_dir:
        from ..core.meshy_client import load_persistent_config
        cfg = load_persistent_config()
        if "meshy_use_local_cache" in cfg:
            use_local = bool(cfg["meshy_use_local_cache"])
        custom_dir = cfg.get("meshy_cache_dir", "").strip()

    # Prioritize local blend folder if enabled and blend file is saved
    if use_local and bpy.data.is_saved and bpy.data.filepath:
        blend_dir = os.path.dirname(bpy.data.filepath)
        cache_dir = os.path.join(blend_dir, "rextools_meshy")
    elif custom_dir and os.path.isdir(custom_dir):
        cache_dir = os.path.join(custom_dir, "rextools_meshy")
    else:
        cache_dir = os.path.join(tempfile.gettempdir(), "rextools_meshy")

    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir

def _redraw_all_areas():
    """Forces redraw of 3D Viewport and UI panels."""
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()


def _sync_task_queue_items(props):
    """Synchronize props.task_queue_items collection with active tasks in TASK_QUEUE."""
    if not props:
        return
    active_tasks = [t for t in TASK_QUEUE if t.get("status") in ("RUNNING", "QUEUED")]
    if not active_tasks:
        if len(props.task_queue_items) > 0:
            props.task_queue_items.clear()
        return

    curr_ids = [item.task_id for item in props.task_queue_items]
    active_ids = [t.get("id", "") for t in active_tasks]

    if curr_ids != active_ids:
        props.task_queue_items.clear()
        for t in active_tasks:
            item = props.task_queue_items.add()
            item.task_id = t.get("id", "")
            item.title = t.get("title", "Task")
            item.task_type = t.get("task_type", "")
            item.status = t.get("status", "QUEUED")
            item.progress = int(t.get("progress", 0))
    else:
        for item, t in zip(props.task_queue_items, active_tasks):
            item.title = t.get("title", "Task")
            item.task_type = t.get("task_type", "")
            item.status = t.get("status", "QUEUED")
            item.progress = int(t.get("progress", 0))


def _meshy_task_timer():
    global _TIMER_REGISTERED
    scene = bpy.context.scene
    props = getattr(scene, "rex_meshy_props", None)

    # 1. Process completions and errors across all tasks in queue
    for task in list(TASK_QUEUE):
        status = task.get("status")

        # Handle completed task that needs import into Blender
        if status == "COMPLETED" and not task.get("imported"):
            task["imported"] = True
            result_path = task.get("result_filepath", "")
            target_name = task.get("target_obj_name", "")
            replace_sel = task.get("replace_selected", True)
            task_type = task.get("task_type", "")

            try:
                if result_path and os.path.isfile(result_path):
                    if task_type == 'IMAGE_TO_MESH':
                        new_mesh = _replace_or_import_mesh(
                            result_path,
                            target_name,
                            replace_selected=False,
                            switch_to_material_preview=bool(task.get("has_texture", False)),
                        )
                        result_name = task.get("result_name", "")
                        if result_name:
                            new_mesh.name = result_name
                            new_mesh.data.name = result_name
                        if props:
                            props.last_imported_object = new_mesh.name
                        notify.success(f"Generated 3D mesh '{new_mesh.name}' imported!")
                    elif task_type == 'REMESH':
                        new_mesh = meshy_io._import_retopo_mesh(result_path, target_name)
                        if props:
                            props.last_imported_object = new_mesh.name
                        notify.success(f"Retopo '{new_mesh.name}' imported; source hidden as '{new_mesh.name}_high'.")
                    elif task_type in ('UV_UNWRAP_ONLY', 'RETEXTURE', 'CHAINED_UNWRAP_TEXTURE'):
                        new_mesh = _replace_or_import_mesh(
                            result_path,
                            target_name,
                            replace_selected=replace_sel,
                            switch_to_material_preview=(task_type in ('RETEXTURE', 'CHAINED_UNWRAP_TEXTURE')),
                        )
                        if props:
                            props.last_imported_object = new_mesh.name
                        if task_type == 'UV_UNWRAP_ONLY':
                            if props:
                                props.uv_mode = 'PRESERVE'
                            notify.success(f"Selected mesh '{new_mesh.name}' replaced with UV unwrapped model!")
                        else:
                            notify.success(f"Selected mesh '{new_mesh.name}' replaced with PBR textured model!")

                    if props:
                        props.last_result_filepath = result_path
                        size_mb = os.path.getsize(result_path) / (1024 * 1024)
                        props.last_result_size = f"{size_mb:.2f} MB"
            except Exception as e:
                task["import_failed"] = True
                notify.error(f"Error importing '{task['title']}': {str(e)}")
            finally:
                _clean_task_temp_files(task)
                for _refresh in list(CREDIT_REFRESHERS):
                    try:
                        _refresh()
                    except Exception:
                        pass

        elif status == "FAILED" and not task.get("reported"):
            task["reported"] = True
            notify.error(f"Meshy Task Failed ({task['title']}): {task.get('error')}")
            _clean_task_temp_files(task)

        elif status == "CANCELLED" and not task.get("cleaned"):
            task["cleaned"] = True
            _clean_task_temp_files(task)

    # 2. Dispatch any queued tasks if slots opened up
    _dispatch_task_queue()

    # 3. Check for active tasks
    active_tasks = [t for t in TASK_QUEUE if t.get("status") in ("RUNNING", "QUEUED")]

    if active_tasks:
        if props:
            props.is_processing = True
            # Find the running task with highest progress
            running_tasks = [t for t in active_tasks if t.get("status") == "RUNNING"]
            display_task = running_tasks[0] if running_tasks else active_tasks[0]
            props.task_progress = display_task.get("progress", 0)
            props.status_message = display_task.get("status_message", "Processing...")
            props.task_type = display_task.get("task_type", "")
            props.task_id = display_task.get("meshy_task_id", "")
            _sync_task_queue_items(props)

        _set_statusbar_active(True)
        _redraw_all_areas()
        return 0.5  # Check again in 0.5s

    # 4. No active tasks remain
    _notify_batch_finished()
    if props:
        props.is_processing = False
        props.task_progress = 0
        props.status_message = "Ready"
        _sync_task_queue_items(props)

    _set_statusbar_active(False)
    _redraw_all_areas()
    _TIMER_REGISTERED = False
    return None

def _notify_enabled() -> bool:
    addon_name = ".".join(__package__.split(".")[:3]) if __package__ and __package__.startswith("bl_ext.") else (__package__.partition('.')[0] if __package__ else "RexTools3")
    entry = bpy.context.preferences.addons.get(addon_name)
    return bool(getattr(getattr(entry, "preferences", None), "ai_notify_on_finish", True))


def _notify_batch_finished():
    """Once the queue drains, send one desktop notification summing up the tasks that ended since the last one."""
    ended = [t for t in TASK_QUEUE if t.get("status") in ("COMPLETED", "FAILED") and not t.get("summarized")]
    for t in ended:
        t["summarized"] = True
    if not ended or not _notify_enabled():
        return
    ok = [t for t in ended if t.get("status") == "COMPLETED" and not t.get("import_failed")]
    failed = len(ended) - len(ok)
    if len(ended) == 1:
        title = ok[0]["title"] if ok else f"Failed: {ended[0]['title']}"
    else:
        title = f"{len(ok)} of {len(ended)} tasks done"
    body = "AI 3D Studio queue finished." + (f" {failed} failed, see Blender." if failed else "")
    from . import desktop_notify
    desktop_notify.send(f"RexTools3: {title}", body)


def _clean_temp_files():
    """Remove any temporary files tracked in TASK_STATE."""
    for fpath in TASK_STATE.get("temp_files", []):
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
            except Exception:
                pass
    TASK_STATE["temp_files"].clear()

def _get_short_meshy_status(task_type: str, status_msg: str) -> str:
    msg_l = (status_msg or "").lower()
    if "download" in msg_l:
        return "Downloading model..."
    if task_type == 'REMESH':
        return "Retopologizing..."
    if "stage 1" in msg_l or "unwrap" in msg_l or task_type == 'UV_UNWRAP_ONLY':
        return "UV unwrapping..."
    if "texture" in msg_l or "pbr" in msg_l or task_type in ('RETEXTURE', 'CHAINED_UNWRAP_TEXTURE'):
        return "Mesh texturing..."
    if "mesh" in msg_l or task_type == 'IMAGE_TO_MESH':
        return "Mesh generating..."
    return "Mesh generating..."


def _draw_meshy_status_middle(header, context):
    """Draws a complete status bar layout with the progress bar in the exact center."""
    scene = getattr(context, "scene", None)
    props = getattr(scene, 'rex_meshy_props', None) if scene else None
    layout = header.layout

    # 1. Left side input/keymap shortcuts
    try:
        layout.template_input_status()
    except Exception:
        pass

    # 2. Expanding spacer to push towards center
    if hasattr(layout, "separator_spacer"):
        layout.separator_spacer()

    # 3. Center: Meshy Progress Bar Widget
    if props and props.is_processing:
        row = layout.row(align=True)
        task_type = getattr(props, "task_type", "") or TASK_STATE.get("task_type", "")
        short_text = _get_short_meshy_status(task_type, props.status_message)

        # Active tasks badge
        active_count = len([t for t in TASK_QUEUE if t.get("status") in ("RUNNING", "QUEUED")])
        badge = f" ({active_count})" if active_count > 1 else ""

        sub = row.row(align=True)
        if hasattr(sub, "ui_units_x"):
            sub.ui_units_x = 14.0
        sub.prop(
            props, "task_progress",
            text=f"{short_text}{badge}",
            icon='TIME',
            slider=True
        )
        row.operator("rextools3.meshy_cancel_task", text="", icon='CANCEL')

    # Also display any active reports banner (e.g. Save notifications)
    try:
        layout.template_reports_banner()
    except Exception:
        pass

    # 4. Expanding spacer to push stats to the right
    if hasattr(layout, "separator_spacer"):
        layout.separator_spacer()

    # 5. Right side scene statistics and version info
    try:
        r = layout.row()
        r.alignment = 'RIGHT'
        r.template_status_info()
    except Exception:
        pass


_draw_meshy_status = _draw_meshy_status_middle


def remove_legacy_statusbar_callbacks():
    """Drop lingering header append callbacks from previous versions."""
    for cb in (_draw_meshy_status, _draw_meshy_status_middle):
        try:
            bpy.types.STATUSBAR_HT_header.remove(cb)
        except Exception:
            pass
