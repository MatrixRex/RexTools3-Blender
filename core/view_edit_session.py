"""View Edit session: request -> Thundercloud inpaint (worker thread) -> align -> decal projection, with revert.

Four modes:
  SCREEN      the mask is painted on the viewport; one view is sent (view_capture renders it).
  SURFACE     the mask is painted on the mesh; several views go in one grid image (view_edit_grid).
  SEQUENTIAL  the mask is painted on the mesh; the views go one after another, each continuing the last
              (view_edit_sequential).
  REFINE      no mask: the surface the current view faces (seen or hidden, minus locked texels) is redrawn in the
              style of the pinned views, the user's view first, then crevice views (view_edit_refine).

One session at a time, kept in memory (not saved with the .blend). The worker thread only does the HTTP call;
everything touching bpy runs on the main thread (operators and the poll timer).
"""
import time
import hashlib
import threading
import numpy as np
import bpy

from . import notify
from . import thundercloud_client as tc
from . import view_capture as vc
from . import view_edit_image as vei
from . import view_edit_grid as grid
from . import view_edit_sequential as seq
from . import view_edit_refine as refine
from . import surface_mask
from . import decal_projector
from . import edit_layer

SEND_SIZE = 1024
PREVIEW_VIEW = "ViewEdit_View"
PREVIEW_ANSWER = "ViewEdit_Answer"

PROMPT = (
    "Inpaint: change only the masked (transparent in the mask) area of the first image, as the instruction says, "
    "and blend it seamlessly into the rest. The first image is an unlit, flat-colour render of a 3D model's colour "
    "texture seen from one viewpoint. Keep it unlit: no shading, shadows, highlights, reflections or lighting. Match "
    "the existing texture's art style, colours and level of detail, and follow the surface's perspective. Fill the "
    "whole masked area with the new content: never leave it empty, black or transparent. Keep everything outside "
    "the masked area, the plain grey background and the framing exactly the same."
)
MARKED_NOTE = (
    " The second image is the same view with the area to change tinted red: put the new content exactly there, "
    "nowhere else, and do not draw the red tint itself."
)
BACKGROUND = 0.5  # plain grey behind the object: the image sent is fully opaque
REFERENCE_NOTE = " The images after the second are style references only: do not copy their framing."

SESSION = {}


def _new_session():
    return dict(mode="SCREEN", obj="", slots={}, status="IDLE", message="", error="", thread=None,
                answer_png=None, started=0.0, applied=False, mask_key=None, samples=None, samples_key=None, coverage=None,
                views=None, edits=None, uv_mask=None, sd=None, margin=0.0, texel=0.0,
                view=None, clean=None, mask=None, square=None,   # screen mode
                tiles=None, smasks=None, count=0,                # surface (grid) mode
                plan=None, request=None, timings=[])             # sequential mode, per-request seconds


def get():
    if not SESSION:
        SESSION.update(_new_session())
    return SESSION


def busy():
    return get()["status"] == "GENERATING"


def clear():
    s = get()
    s.clear()
    s.update(_new_session())
    vc.remove_temp_camera()


def _redraw():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type in ('VIEW_3D', 'IMAGE_EDITOR'):
                area.tag_redraw()


def _slots(obj):
    targets = vc.target_images(obj)
    if not targets:
        raise RuntimeError(f"'{obj.name}' has no image texture on Base Color")
    return {i: img.name for i, img in targets.items()}


# ---------------------------------------------------------------------------
# Screen mode: capture
# ---------------------------------------------------------------------------

def capture(context, obj, region, rv3d, space, mask, isolate=True):
    """Render the target from the current view and start a session with the painted mask (region-sized)."""
    slots = _slots(obj)
    _settle(obj)  # a new capture is a new edit: keep the previous one by baking it in
    cam = vc.camera_from_view(context.scene, region, rv3d, space)
    w, h = region.width, region.height
    clean = vc.render_flat(context, cam, obj, w, h, isolate)
    view = vc.view_from_camera(cam, w, h)
    vc.remove_temp_camera()
    clear()
    s = get()
    s.update(mode="SCREEN", obj=obj.name, view=view, clean=clean, mask=mask.astype(np.float32), status="CAPTURED",
             message="View captured. Write a prompt and press Generate.", slots=slots)
    vc.store_preview(PREVIEW_VIEW, clean)
    _redraw()


def _mask_key(obj):
    img = surface_mask.get_mask(obj)
    if img is None:
        return None
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    return hashlib.sha1(px[::97].tobytes()).hexdigest()


USED_MASKS = {}  # object name -> key of the surface mask its last edit was generated from


def mask_used(obj):
    """Whether the object's surface mask already made an edit (still in place, applied or removed)."""
    key = USED_MASKS.get(obj.name)
    return key is not None and key == _mask_key(obj)


def _lock_refine(obj):
    """A refine that is kept (applied, or baked by the next edit) locks its region, except where it was erased."""
    s = get()
    if s["mode"] == "REFINE" and s["obj"] == obj.name and s["plan"]:
        area = s["plan"]["core"].copy()
        for name in edit_layer.layers_of(obj):
            keep = edit_layer.keep_array(name, *area.shape[::-1])
            if keep is not None:
                area *= keep > 0.5
        refine.lock(obj, area)


def _settle(obj, mode=None, key=None):
    """Before a new edit: an existing edit layer is replaced when this is the same edit generated again (same
    object, mode and surface mask or refine view), otherwise it is kept by baking it into the texture. Returns the
    mask key."""
    if key is None:
        key = _mask_key(obj) if mode else None
    if edit_layer.has_layer(obj):
        s = get()
        if mode and s["obj"] == obj.name and s["mode"] == mode and s["mask_key"] == key:
            edit_layer.discard(obj)
        else:
            _lock_refine(obj)
            p = bpy.context.scene.rex_view_edit_props
            changed = edit_layer.bake(obj, p.layer_opacity, p.edge_grow, p.edge_softness)
            notify.info(f"Previous edit applied to {', '.join(changed)}")
    return key


def _screen_request(s):
    sq, side, box = vei.to_square(s["clean"])
    a = sq[..., 3:4]
    sq = np.concatenate([sq[..., :3] * a + BACKGROUND * (1 - a), np.ones_like(a)], axis=-1)
    msk = vei.api_mask(s["mask"], side, box)
    n = min(SEND_SIZE, side)
    # Image models treat the mask as a hint: the same view with the area tinted red pins down where to paint.
    t = (1.0 - msk[..., 3:4]) * 0.6
    marked = sq.copy()
    marked[..., :3] = sq[..., :3] * (1 - t) + np.array([1.0, 0.0, 0.0], np.float32) * t
    s["square"] = (side, box)
    return (PROMPT + MARKED_NOTE, vc.png_bytes(vei.resize(sq, n, n)), vc.png_bytes(vei.resize(msk, n, n)),
            [vc.png_bytes(vei.resize(marked, n, n))])


# ---------------------------------------------------------------------------
# Generate (worker thread + poll timer)
# ---------------------------------------------------------------------------

def _worker(s, prompt, image_png, mask_png, refs, chat_model, image_model, quality):
    try:
        s["answer_png"] = tc.edit_image(prompt, image_png, mask_png, refs, chat_model, image_model, quality)
        s["status"] = "ANSWERED"
    except Exception as e:
        s["error"] = str(e)
        s["status"] = "FAILED"


def generate(props, obj=None, viewport=None):
    """Send the request for the current mode. Surface modes build it from `obj`'s painted mesh mask; Refine from
    the viewport (context, region, region_3d, space)."""
    s = get()
    if busy():
        raise RuntimeError("A request is already running")
    if props.mode == 'REFINE':
        if obj is None or viewport is None:
            raise RuntimeError("Select the object to refine and press Refine in a 3D Viewport")
        slots = _slots(obj)
        view = refine.viewport_view(*viewport)
        key = refine.view_key(view)
        _settle(obj, "REFINE", key)
        plan = refine.plan(obj, view, props)
        req = refine.next_request(plan, obj)
        if req is None:
            raise RuntimeError("No camera can see the region. Orbit closer or raise Region Angle")
        clear()
        s = get()
        s.update(mode="REFINE", obj=obj.name, slots=slots, plan=plan, uv_mask=plan["uv_mask"], sd=plan["sd"],
                 margin=props.mask_margin, texel=plan["texel"], views=[], edits=[], started=time.time(),
                 mask_key=key, coverage=plan["coverage"])
        _send(s, props, req["prompt"], req["image_png"], req["mask_png"], req["refs"], req["preview"])
        return
    if props.mode == 'SEQUENTIAL':
        if obj is None:
            raise RuntimeError("Select the object to edit")
        slots = _slots(obj)
        key = _settle(obj, "SEQUENTIAL")
        plan = seq.plan(obj, int(props.grid_views), props.mask_margin)
        clear()
        s = get()
        s.update(mode="SEQUENTIAL", obj=obj.name, slots=slots, plan=plan, uv_mask=plan["uv_mask"],
                 sd=plan["sd"], margin=props.mask_margin, texel=plan["texel"],
                 views=[], edits=[], started=time.time(), mask_key=key, coverage=plan["coverage"])
        USED_MASKS[obj.name] = key
        req = seq.next_request(plan, obj)
        _send(s, props, req["prompt"], req["image_png"], req["mask_png"], req["refs"], req["preview"])
        return
    if props.mode == 'SURFACE':
        if obj is None:
            raise RuntimeError("Select the object to edit")
        slots = _slots(obj)
        key = _settle(obj, "SURFACE")
        req = grid.build(obj, int(props.grid_views), props.mask_margin)
        clear()
        s = get()
        s.update(mode="SURFACE", obj=obj.name, slots=slots, views=req["views"], tiles=req["tiles"],
                 smasks=req["smasks"], uv_mask=req["uv_mask"], count=req["count"], mask_key=key,
                 sd=req["sd"], margin=props.mask_margin, texel=req["texel"],
                 coverage=req["coverage"])
        USED_MASKS[obj.name] = key
        vc.store_preview(PREVIEW_VIEW, req["preview"])
        prompt, image_png, mask_png, refs = req["prompt"], req["image_png"], req["mask_png"], req["refs"]
    else:
        if s["clean"] is None:
            raise RuntimeError("Paint a mask first")
        prompt, image_png, mask_png, refs = _screen_request(s)
    s["started"] = time.time()
    _send(s, props, prompt, image_png, mask_png, refs)


def _send(s, props, prompt, image_png, mask_png, refs, preview=None):
    refs = list(refs)
    if props.reference_image:
        ref = vc.image_to_array(props.reference_image)
        rh, rw = ref.shape[:2]
        f = min(1.0, SEND_SIZE / max(rw, rh))
        refs.append(vc.png_bytes(vei.resize(ref, max(1, round(rw * f)), max(1, round(rh * f)))))
    instruction = props.prompt.strip() or (refine.DEFAULT_INSTRUCTION if s["mode"] == "REFINE" else "")
    prompt += (REFERENCE_NOTE if len(refs) > 1 else "") + "\n\nInstruction: " + instruction
    if preview is not None:
        vc.store_preview(PREVIEW_VIEW, preview)
    s.update(status="GENERATING", error="", answer_png=None, sent_at=time.time(),
             message="Waiting for Thundercloud...")
    t = threading.Thread(target=_worker, daemon=True,
                         args=(s, prompt, image_png, mask_png, refs, props.chat_model.strip() or tc.DEFAULT_CHAT_MODEL,
                               props.image_model.strip() or tc.DEFAULT_IMAGE_MODEL, props.quality.lower()))
    s["thread"] = t
    t.start()
    if not bpy.app.timers.is_registered(_poll):
        bpy.app.timers.register(_poll, first_interval=1.0)


def _poll():
    s = get()
    if s["status"] == "GENERATING":
        s["message"] = f"Waiting for Thundercloud... {int(time.time() - s['started'])} s"
        _redraw()
        return 1.0
    if s["status"] == "FAILED":
        notify.error(f"View Edit failed: {s['error'][:200]}")
        s["status"] = "CAPTURED"
        s["message"] = "Generate failed. See the error and try again."
        _redraw()
        return None
    if s["status"] == "ANSWERED":
        try:
            _finish(s)
        except Exception as e:
            s["status"] = "CAPTURED"
            s["error"] = str(e)
            s["message"] = "Could not use the answer."
            notify.error(f"View Edit: {e}")
        _redraw()
        if busy():  # a sequential edit sent its next view
            return 1.0
    return None


def _finish_sequential(s, answer):
    props = bpy.context.scene.rex_view_edit_props
    plan = s["plan"]
    steps = refine if s["mode"] == "REFINE" else seq
    view, edit, aligned = steps.finish_step(plan, answer)
    s["views"].append(view)
    s["edits"].append(edit)
    vc.store_preview(PREVIEW_ANSWER, aligned)
    obj = bpy.data.objects.get(s["obj"])
    nxt = steps.next_request(plan, obj) if obj is not None else None
    if nxt is not None:
        apply(props, fill_gaps=False)  # the next view is rendered from the texture as this one left it
        done, total = len(s["views"]), len(plan["views"])
        _send(s, props, nxt["prompt"], nxt["image_png"], nxt["mask_png"], nxt["refs"], nxt["preview"])
        s["message"] = f"View {done + 1} of up to {total}: waiting for Thundercloud..."
        return
    stats = apply(props)
    secs = int(time.time() - s["started"])
    gaps = f", {stats['filled']:,} gap texels filled" if stats.get("filled") else ""
    seen = f", cameras see {s['coverage'] * 100:.0f}% of the mask" if s.get("coverage") is not None else ""
    s["message"] = (f"Projected {len(s['views'])} views ({secs} s, {stats['texels']:,} texels{gaps}{seen}). "
                    "Tweak and Re-project, or Revert.")
    notify.success("View Edit projected onto the texture")


def _finish(s):
    s["timings"].append(round(time.time() - s.get("sent_at", s["started"]), 1))
    answer = vc.png_from_bytes(s["answer_png"])
    if s["mode"] in ("SEQUENTIAL", "REFINE"):
        _finish_sequential(s, answer)
        return
    if s["mode"] == "SURFACE":
        edits, shown = grid.finish(s, answer)
        s["edits"] = edits
        vc.store_preview(PREVIEW_ANSWER, vei.resize(answer, 1024, 1024))
        masks, cuts = s["smasks"], shown
    else:
        side, box = s["square"]
        cut = vei.align_answer(s["clean"], vei.from_square(answer, side, box), s["mask"])
        edit = cut.copy()
        # Where the answer itself is transparent there is nothing to paint: keep the texture, never paint black.
        edit[..., 3] = vei.feathered(s["mask"]) * cut[..., 3]
        s["views"], s["edits"], s["uv_mask"] = [s["view"]], [edit], None
        vc.store_preview(PREVIEW_ANSWER, cut)
        masks, cuts = [s["mask"]], [cut]
    s["status"] = "READY"
    secs = int(time.time() - s["started"])
    painted = np.concatenate([c[..., 3][m > 0.5] for c, m in zip(cuts, masks)])
    filled = float(painted.mean()) if painted.size else 1.0
    stats = apply(bpy.context.scene.rex_view_edit_props)
    gaps = f", {stats['filled']:,} gap texels filled" if stats.get("filled") else ""
    seen = f", cameras see {s['coverage'] * 100:.0f}% of the mask" if s.get("coverage") is not None else ""
    s["message"] = f"Projected ({secs} s, {stats['texels']:,} texels{gaps}{seen})."
    if filled < 0.5:
        s["message"] = f"The answer left {100 - filled * 100:.0f}% of the mask empty. Try Generate again."
        notify.warning("Thundercloud left the masked area empty. Try Generate again")
    else:
        notify.success("View Edit projected onto the texture")


# ---------------------------------------------------------------------------
# Project / revert
# ---------------------------------------------------------------------------

def apply(props, fill_gaps=True):
    """Project the edits into the object's edit layers (the textures themselves are not touched)."""
    s = get()
    obj = bpy.data.objects.get(s["obj"])
    if obj is None or not s["edits"]:
        raise RuntimeError("Nothing to project")
    targets = {}
    for slot, name in s["slots"].items():
        if bpy.data.images.get(name) is not None:
            targets.setdefault(name, set()).add(slot)
    # The slow sampling only changes with the edits; slider moves just re-weight the cached samples.
    key = (obj.name, id(s["views"]), len(s["views"]), id(s["edits"]), len(s["edits"]), id(s["uv_mask"]),
           tuple(sorted((n, tuple(v)) for n, v in targets.items())))
    if s["samples_key"] != key:
        s["samples"] = decal_projector.sample(obj, s["views"], s["edits"], targets, s["uv_mask"],
                                              sd=s["sd"])
        s["samples_key"] = key
        for name in targets:  # the material turns this into the mask edge (Edge Grow / Softness: instant)
            if s["sd"] is not None:
                edit_layer.write_sd(name, s["sd"], s["margin"], s["texel"])
            else:
                edit_layer.remove_sd(name)
    stats, layers = decal_projector.shade(s["samples"], props.depth, props.depth_feather, props.angle_start,
                                          props.angle_end, fill_gaps and props.fill_hidden, s["margin"])
    for name in targets:
        if name in layers:
            oy, ox, rgb, a = layers[name]
            edit_layer.write_layer(bpy.data.images[name], oy, ox, rgb, a)
        elif edit_layer.get_layer(name) is not None:
            bpy.data.images.remove(edit_layer.get_layer(name))
    edit_layer.add_nodes(obj, props.layer_opacity, props.edge_grow, props.edge_softness)
    s["applied"] = True
    s["status"] = "READY"
    return stats


def remove_edit():
    """Delete the edit layer: the texture shows as it was. The session stays, so Re-project brings it back."""
    s = get()
    obj = bpy.data.objects.get(s["obj"])
    if obj is not None:
        edit_layer.discard(obj)
    s["applied"] = False
    s["message"] = "Edit removed. Re-project to bring it back."


def bake_edit(obj, props):
    """Write the edit layer into the texture for good and end the session."""
    _lock_refine(obj)
    changed = edit_layer.bake(obj, props.layer_opacity, props.edge_grow, props.edge_softness)
    if get()["obj"] == obj.name:
        clear()
    return changed


# ---------------------------------------------------------------------------
# Live projection settings: re-project shortly after a slider stops moving
# ---------------------------------------------------------------------------

_LIVE = {"due": 0.0}
LIVE_DELAY = 0.35


def schedule_reproject():
    s = get()
    if not s["edits"] or not s["applied"] or busy():
        return
    _LIVE["due"] = time.time() + LIVE_DELAY
    if not bpy.app.timers.is_registered(_live_tick):
        bpy.app.timers.register(_live_tick, first_interval=LIVE_DELAY)


def _live_tick():
    wait = _LIVE["due"] - time.time()
    if wait > 0.02:
        return wait
    s = get()
    if s["edits"] and s["applied"] and not busy():
        try:
            t = time.time()
            stats = apply(bpy.context.scene.rex_view_edit_props)
            s["message"] = f"Updated in {time.time() - t:.1f} s ({stats['texels']:,} texels)."
        except Exception as e:
            s["message"] = f"Could not update: {e}"
        _redraw()
    return None
