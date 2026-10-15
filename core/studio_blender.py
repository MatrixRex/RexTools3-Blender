"""Blender-side actions for Studio Link (main thread only).

load_images: put the studio's images into Blender and set the latest one as AI 3D Studio's model input (with its
polycount) or its texture reference, with the card's multi-view turnaround (left/back/right) in the multi-view slots.
Generation is not started: you press Generate in AI 3D Studio.
image_to_3d: queue Meshy image-to-3D right away (kept for older studio versions).
"""
import os
import bpy

from . import notify
from .ai_provider import ImageTo3DSpec, ProviderError, get_provider
from .ai_queue import _queue_task, _get_cache_dir

SMART_MAX = 15000      # Meshy Smart Topology triangle limit


def _redraw():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            area.tag_redraw()


SIDES = ("left", "back", "right")


def _load(path, name):
    img = bpy.data.images.load(path, check_existing=True)
    img.name = name
    return img


def _set_views(props, prefix, views):
    """Fill the multi-view slots (prefix 'mv_' or 'retex_mv_'); sides without a view are cleared."""
    for side in SIDES:
        slot = getattr(props, f"{prefix}{side}", None)
        if slot is not None:
            slot.filepath = ""
            slot.image = views.get(side)


def load_images(items):
    """items: [{"key", "name", "image" (absolute path), "polycount", "target" ("model"|"texture"),
    "views" ({"left"|"back"|"right": path})}]. Loads each as a Blender image; the last one goes into AI 3D Studio
    as the model input or the texture reference. Returns [{"key", "name", "image"} or {"key", "name", "error"}]."""
    props = getattr(bpy.context.scene, "rex_meshy_props", None)
    out = []
    last = None
    for it in items:
        key, name = str(it.get("key", "")), str(it.get("name") or "image")[:60]
        path = str(it.get("image", ""))
        if not os.path.isfile(path):
            out.append({"key": key, "name": name, "error": f"Image not found: {path}"})
            continue
        try:
            img = _load(path, name)
            views = {}
            for side, vpath in (it.get("views") or {}).items():
                if side in SIDES and os.path.isfile(str(vpath)):
                    views[side] = _load(str(vpath), f"{name} {side}")
            out.append({"key": key, "name": name, "image": img.name})
            last = (img, max(100, int(it.get("polycount") or 2000)), views, it.get("target") or "model")
        except Exception as e:
            out.append({"key": key, "name": name, "error": str(e)[:300]})
    if last and props is not None:
        img, polycount, views, target = last
        if target == "texture":
            props.active_tab = 'RETEXTURE'
            props.retexture_image_source = 'BLENDER'
            props.retexture_blender_image = img
            if hasattr(props, "retexture_use_multiview"):
                props.retexture_use_multiview = bool(views)
                _set_views(props, "retex_mv_", views)
            _redraw()
        else:
            props.active_tab = 'IMAGE_TO_MESH'
            props.image_source = 'BLENDER'
            props.blender_image = img
            if hasattr(props, "use_multiview"):
                props.use_multiview = bool(views)
                _set_views(props, "mv_", views)
    if last and props is not None and last[3] != "texture":
        if props.provider == 'MESHY':
            # Smart Topology T2 has no multi-view: with views, use a Standard mode at the card's polycount.
            if polycount <= SMART_MAX and not last[2]:
                props.generation_mode = 'SMART_T2'
                props.polycount_smart = max(500, polycount)
            else:
                props.generation_mode = 'STANDARD_7_1'
                props.polycount_standard = max(1000, polycount)
        _redraw()
    loaded = sum(1 for r in out if r.get("image"))
    if loaded:
        where = "UV+Tex reference" if last and last[3] == "texture" else "input"
        extra = f" with {len(last[2])} views" if last and last[2] else ""
        notify.info(f"Asset Studio: {loaded} image{'s' if loaded > 1 else ''} ready as AI 3D Studio {where}{extra}. Press Generate when ready")
    return out


def image_to_3d(items):
    """items: [{"key", "name", "image" (absolute path), "polycount"}]. Uses the AI 3D Studio settings
    (topology, symmetry, texture, PBR, resolution); each item keeps its own polycount.
    Returns [{"key", "name", "task"} or {"key", "name", "error"}]."""
    context = bpy.context
    props = context.scene.rex_meshy_props
    provider = get_provider("MESHY")
    try:
        session = provider.session(context)
    except ProviderError as e:
        raise ValueError(str(e))
    cache_dir = _get_cache_dir(context)
    out = []
    for it in items:
        key, name = str(it.get("key", "")), str(it.get("name") or "model")[:60]
        image = str(it.get("image", ""))
        if not os.path.isfile(image):
            out.append({"key": key, "name": name, "error": f"Image not found: {image}"})
            continue
        polycount = max(100, int(it.get("polycount") or 2000))
        spec = ImageTo3DSpec(
            image_path=image,
            polycount=polycount,
            topology=props.topology,
            symmetry=props.symmetry_mode,
            texture=props.should_texture,
            pbr=props.enable_pbr,
            mode="SMART_T2" if polycount <= SMART_MAX else "STANDARD_7_1",
            texture_resolution=props.texture_resolution,
            name=name,
        )
        try:
            worker, args = provider.image_to_3d(session, spec, cache_dir)
            task = _queue_task(title=f"Model: {name}", task_type='IMAGE_TO_MESH', worker_target=worker,
                               worker_args=args, target_obj_name="", replace_selected=False)
            out.append({"key": key, "name": name, "task": task["id"]})
        except Exception as e:
            out.append({"key": key, "name": name, "error": str(e)[:300]})
    queued = sum(1 for r in out if r.get("task"))
    if queued:
        notify.info(f"Asset Studio: queued {queued} model{'s' if queued > 1 else ''} in AI 3D Studio")
    return out
