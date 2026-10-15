"""Blender-side actions for Studio Link (main thread only).

load_images: put the studio's images into Blender as AI 3D Studio's model input (named after the card, with its
polycount) or its texture reference, with the card's multi-view turnaround (left/back/right) in the multi-view slots.
With "generate", Generate is pressed for each model right away; otherwise you press it in AI 3D Studio.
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


def _apply_model(props, img, polycount, views, name):
    """Make the image (and its views) AI 3D Studio's model input, named after the card."""
    props.active_tab = 'IMAGE_TO_MESH'
    props.image_source = 'BLENDER'
    props.blender_image = img
    if hasattr(props, "model_name"):
        props.model_name = name
    if hasattr(props, "use_multiview"):
        props.use_multiview = bool(views)
        _set_views(props, "mv_", views)
    if props.provider == 'MESHY':
        # Smart Topology T2 has no multi-view: with views, use a Standard mode at the card's polycount.
        if polycount <= SMART_MAX and not views:
            props.generation_mode = 'SMART_T2'
            props.polycount_smart = max(500, polycount)
        else:
            props.generation_mode = 'STANDARD_7_1'
            props.polycount_standard = max(1000, polycount)


def _apply_texture(props, img, views):
    props.active_tab = 'RETEXTURE'
    props.retexture_image_source = 'BLENDER'
    props.retexture_blender_image = img
    if hasattr(props, "retexture_use_multiview"):
        props.retexture_use_multiview = bool(views)
        _set_views(props, "retex_mv_", views)


def _generate():
    """Press AI 3D Studio's Generate with the current inputs. Returns the queued task id, or raises."""
    from .ai_queue import TASK_QUEUE
    before = {t.get("id") for t in TASK_QUEUE}
    result = bpy.ops.rextools3.meshy_image_to_mesh()
    new = [t for t in TASK_QUEUE if t.get("id") not in before]
    if 'FINISHED' not in result or not new:
        raise ValueError("AI 3D Studio did not start the model (see Blender's status bar for why)")
    return new[-1]["id"]


def load_images(items):
    """items: [{"key", "name", "image" (absolute path), "polycount", "target" ("model"|"texture"),
    "views" ({"left"|"back"|"right": path}), "generate" (bool)}].

    Each image is loaded and set as AI 3D Studio's model input (named after the card) or its texture reference,
    with its views in the multi-view slots. With "generate", Generate is pressed for it right away (model only);
    otherwise the last one stays in the inputs for you to press Generate.
    Returns [{"key", "name", "image", "task"?} or {"key", "name", "error"}]."""
    props = getattr(bpy.context.scene, "rex_meshy_props", None)
    out = []
    loaded = started = 0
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
            target = "texture" if it.get("target") == "texture" else "model"
            row = {"key": key, "name": name, "image": img.name}
            if props is not None:
                if target == "texture":
                    _apply_texture(props, img, views)
                else:
                    _apply_model(props, img, max(100, int(it.get("polycount") or 2000)), views, name)
                    if it.get("generate"):
                        row["task"] = _generate()
                        started += 1
            out.append(row)
            loaded += 1
            last = (target, len(views))
        except Exception as e:
            out.append({"key": key, "name": name, "error": str(e)[:300]})
    _redraw()
    if started:
        notify.info(f"Asset Studio: started {started} model{'s' if started > 1 else ''} in AI 3D Studio")
    elif loaded:
        where = "UV+Tex reference" if last[0] == "texture" else "input"
        extra = f" with {last[1]} views" if last[1] else ""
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
