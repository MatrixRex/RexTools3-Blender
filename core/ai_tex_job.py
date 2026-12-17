"""AI Texturing jobs: send the flat render to the image model (Thundercloud, or Banana 3 via agy) on a worker thread, then (main thread, poll timer) align
the answer, project it into the layer's result images and rebuild the material nodes.

JOBS holds only plain data (object name, uid): layer items go stale, always look them up with ai_tex_layers.find.
The worker thread does the HTTP call only; it never touches bpy.
"""
import time
import threading
import numpy as np
import bpy

from . import notify
from . import thundercloud_client as tc
from . import agy_image
from . import view_capture as vc
from . import view_edit_image as vei
from . import decal_projector
from . import ai_tex_layers as lay
from . import ai_tex_nodes
from . import ai_tex_capture as cap
from . import ai_tex_prompt as pr

JOBS = {}


def busy(uid):
    return uid in JOBS


def busy_object(obj):
    return any(j["obj"] == obj.name for j in JOBS.values())


def _redraw():
    wm = bpy.context.window_manager
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _worker(job, prompt, image_png, refs, image_model, quality):
    try:
        if image_model == "BANANA_3":
            job["answer_png"] = agy_image.generate_edit(prompt, image_png, refs)
        else:
            job["answer_png"] = tc.generate_edit(prompt, image_png, refs, image_model, quality)
        job["status"] = "ANSWERED"
    except Exception as e:
        job["error"] = str(e)
        job["status"] = "FAILED"


def start(context, obj, uid):
    """Render the model with the layers below, send it. Raises RuntimeError when it cannot start."""
    if obj.mode == 'EDIT':
        raise RuntimeError("Leave Edit Mode first")
    if not vc.target_images(obj):
        raise RuntimeError(f"'{obj.name}' has no Base Color image texture")
    if uid in JOBS:
        raise RuntimeError("This layer is already generating")
    found = lay.find(uid)
    if found is None or found[1].camera is None:
        raise RuntimeError("The layer has no camera")
    view = cap.view_for(found[1].camera)
    render, flat = cap.render_solid(obj, view, lay.layers_below(obj, uid))
    s = context.scene.rex_ai_tex_settings
    ref = cap.reference_png(s.reference_image)
    prompt = pr.PROMPT + (pr.REFERENCE_NOTE if ref else "")
    text = s.prompt.strip()
    if text:
        prompt += pr.INSTRUCTION_PREFIX + text
    layer = lay.find(uid)[1]
    layer.prompt = text
    layer.message = "Waiting for Nano Banana 3 (agy)..." if s.image_model == "BANANA_3" else "Waiting for Thundercloud..."
    job = dict(obj=obj.name, view=view, render=render, status="GENERATING", answer_png=None, error="",
               started=time.time())
    thread = threading.Thread(
        target=_worker, daemon=True,
        args=(job, prompt, vc.png_bytes(flat), [ref] if ref else [],
              s.image_model,
              s.quality.lower()))
    job["thread"] = thread
    JOBS[uid] = job
    thread.start()
    if not bpy.app.timers.is_registered(_poll):
        bpy.app.timers.register(_poll, first_interval=1.0, persistent=True)


def _align(render, answer):
    """Line the answer up with the render by the silhouette (the colours are meant to differ, so they are not
    matched back to the old texture)."""
    interior = vei.blur(render[..., 3], 4) > 0.99
    try:
        W, H = render.shape[1], render.shape[0]
        coarse = vei._search(render, answer, interior, 256)
        if coarse and coarse["gain"] > 0.03 and (abs(coarse["k"] - 1) > 0.004 or
                                                 np.hypot(coarse["ox"], coarse["oy"]) > max(W, H) * 0.002):
            fine = vei._search(render, answer, interior, 640,
                               (coarse["k"], coarse["ox"], coarse["oy"])) or coarse
            return vei._warp(answer, fine["k"], fine["ox"], fine["oy"])
    except Exception as e:  # alignment is a refinement; never lose the answer over it
        print(f"[AI Texturing] alignment skipped: {e}")
    return answer


def project(obj, uid, view, edit):
    """Project the aligned answer into the layer's result images and rebuild the nodes. Returns stats."""
    s = bpy.context.scene.rex_ai_tex_settings
    targets = {}
    for slot, img in vc.target_images(obj).items():
        targets.setdefault(img.name, set()).add(slot)
    samples = decal_projector.sample(obj, [view], [edit], targets, None)
    stats, out = decal_projector.shade(samples, s.depth, s.depth_feather, s.angle_start, s.angle_end,
                                       fill_gaps=False)
    for name in targets:
        found = lay.find(uid)
        if found is None:
            return stats
        base = bpy.data.images[name]
        if name in out:
            oy, ox, rgb, a = out[name]
            lay.write_result(found[1], base, oy, ox, rgb, a)
        else:
            lay.drop_result(found[1], base)
    ai_tex_nodes.rebuild(obj)
    return stats


def _finish(uid, job):
    obj = bpy.data.objects[job["obj"]]
    ans = vei.resize(vc.png_from_bytes(job["answer_png"]), cap.SIZE, cap.SIZE)
    render = job["render"]
    edit = _align(render, ans).copy()
    edit[..., 3] = np.clip(vei.blur(render[..., 3], 2) * 2 - 1, 0, 1)
    layer = lay.find(uid)[1]
    lay.write_view_image(layer, edit)
    cap.snapshot(layer, job["view"])
    stats = project(obj, uid, job["view"], edit)
    layer = lay.find(uid)[1]
    secs = int(time.time() - job["started"])
    layer.status = 'READY'
    layer.message = f"Projected ({secs} s, {stats['texels']:,} texels)"
    notify.success("AI Texturing projected onto the model")


def _poll():
    for uid, job in list(JOBS.items()):
        found = lay.find(uid)
        if found is None:
            JOBS.pop(uid, None)
            continue
        if job["status"] == "FAILED":
            found[1].status = 'FAILED'
            found[1].message = job["error"][:200]
            JOBS.pop(uid, None)
            notify.error(f"AI Texturing failed: {job['error'][:200]}")
        elif job["status"] == "ANSWERED":
            obj = bpy.data.objects.get(job["obj"])
            if obj is None:
                JOBS.pop(uid, None)
            elif obj.mode == 'EDIT':
                continue  # the mesh cannot be read in Edit Mode: try again next tick
            else:
                JOBS.pop(uid, None)
                try:
                    _finish(uid, job)
                except Exception as e:
                    again = lay.find(uid)
                    if again is not None:
                        again[1].status = 'FAILED'
                        again[1].message = str(e)[:200]
                    notify.error(f"AI Texturing: {e}")
    _redraw()
    return 1.0 if JOBS else None


def unregister():
    if bpy.app.timers.is_registered(_poll):
        bpy.app.timers.unregister(_poll)
    JOBS.clear()
