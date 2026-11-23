"""Refine view edits: redraw the low-detail side of a texture from the current view, in the style of the sides that
are already good.

The region is picked on the surface, not the screen: every texel inside the view whose surface faces the camera
(within Region Angle), whether the view can see it or not, minus the locked texels. The user's view goes first;
then extra cameras placed around what it could not see (crevices, behind limbs) continue it one after another,
like a sequential edit. Masked texels no camera reaches get the colour around them (Fill Hidden Areas).

Style views are flat renders pinned from the good sides. They go along as style references, and the surface they
saw well is locked: no refine repaints it. Applying a refine locks its region too, so going round the model each
side continues the last.

Pins and locks are images kept in the .blend (fake user, packed on save). Main thread (reads the mesh and images).
"""
import time
import hashlib
import numpy as np
import bpy

from . import view_capture as vc
from . import view_edit_image as vei
from . import grid_views
from . import surface_mask
from .mesh_raster import mesh_arrays, look_at_view, render_view, rasterize, project, bary
from .decal_projector import _to_eye
from .view_edit_grid import textures_for, BACKGROUND
from .view_edit_sequential import _seen_well, MIN_NEW

SEND_SIZE = 1024
TILE = 1024        # crevice view render size
FOV = 30.0
RES = 1024         # texel grid of the region and lock masks
MAX_STYLE_REFS = 3
MIN_HIDDEN = 0.02  # add crevice views only when this share of the region is not seen well from the user's view
STYLE_PREFIX = "ViewEdit_Style_"
LOCK_PREFIX = "ViewEdit_Locked_"

DEFAULT_INSTRUCTION = "Add detail so this side matches the finished sides."

_INTRO = (
    "Refine: the first image is an unlit, flat-colour render of a 3D model's colour texture. Its masked (transparent "
    "in the mask) area is a low-detail, blurry version of the texture. "
)
_KEEP = (
    "Repaint the masked area at much higher detail and quality while keeping what is there: the same layout, shapes, "
    "colours, materials, seams and design elements in the same places, only sharper and more detailed. "
)
_FREE = (
    "Repaint the masked area at much higher detail and quality. You may redesign its details as the instruction "
    "says, but keep its overall colour layout so it still joins the rest of the model. "
)
_STYLE = (
    "The images after the second show other sides of the same model, whose texture is finished: match their art "
    "style, brushwork, level of detail, colour palette and material rendering exactly, so the whole model looks "
    "painted by the same hand. "
)
_CONTINUE = (
    "Part of the area may already have been refined (it shows around the mask): continue that work seamlessly into "
    "the masked area, matching its shapes, colours and details exactly. "
)
_RULES = (
    "Where finished texture shows around the mask, continue it seamlessly into the masked area. Keep it unlit: no "
    "shading, shadows, highlights, reflections or lighting. Follow the surface's perspective. Fill the whole masked "
    "area: never leave it empty, black or transparent. Keep everything outside the masked area, the plain grey "
    "background and the framing exactly the same. The second image is the same view with the area to change tinted "
    "red: put the new content exactly there, and do not draw the red tint."
)


def _prompt(step, styles, strength):
    return (_INTRO + (_KEEP if strength == 'KEEP' else _FREE) + (_STYLE if styles else "")
            + (_CONTINUE if step else "") + _RULES)


# ---------------------------------------------------------------------------
# The user's view
# ---------------------------------------------------------------------------

def viewport_view(context, region, rv3d, space):
    """Projection data for exactly what the viewport region shows, at most SEND_SIZE pixels on its long side."""
    cam = vc.camera_from_view(context.scene, region, rv3d, space)
    try:
        f = SEND_SIZE / max(region.width, region.height)
        return vc.view_from_camera(cam, max(8, round(region.width * f)), max(8, round(region.height * f)))
    finally:
        vc.remove_temp_camera()


def view_key(view):
    """Same key for the same view (refining it again replaces the last refine instead of keeping it)."""
    return hashlib.sha1(np.round(view["pm"], 3).tobytes()).hexdigest()


# ---------------------------------------------------------------------------
# Texels as surface points
# ---------------------------------------------------------------------------

_TEXELS = {}


def texel_points(mesh, res=RES):
    """Every texel the mesh covers on a res x res grid: rows, columns, world positions, normals."""
    key = (res, len(mesh["p"]), float(mesh["p"].sum()), float(mesh["uv"].sum()))
    if key in _TEXELS:
        return _TEXELS[key]
    ys_all, xs_all, pts, nrm = [], [], [], []
    for i in range(len(mesh["p"])):
        t = mesh["uv"][i] * res
        x0, y0 = np.floor(t.min(0)).astype(int)
        x1, y1 = np.ceil(t.max(0)).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, res - 1), min(y1, res - 1)
        if x0 > x1 or y0 > y1:
            continue
        ys, xs = np.mgrid[y0:y1 + 1, x0:x1 + 1]
        b, _ = bary(t, xs + 0.5, ys + 0.5)
        if b is None:
            continue
        keep = (b >= -1e-6).all(0)
        if not keep.any():
            continue
        bk = b[:, keep].T
        ys_all.append(ys[keep])
        xs_all.append(xs[keep])
        pts.append(bk @ mesh["p"][i])
        nn = bk @ mesh["n"][i]
        nrm.append(nn / (np.linalg.norm(nn, axis=1, keepdims=True) + 1e-12))
    if not pts:
        raise RuntimeError("The mesh's UVs cover no texels")
    out = (np.concatenate(ys_all), np.concatenate(xs_all), np.concatenate(pts), np.concatenate(nrm))
    _TEXELS.clear()
    _TEXELS[key] = out
    return out


# ---------------------------------------------------------------------------
# Locks and style pins (images in the .blend)
# ---------------------------------------------------------------------------

def _keep(img):
    img.use_fake_user = True  # nothing uses these images: without this they are dropped on save
    try:
        img.pack()
    except Exception as e:
        print(f"[View Edit] could not pack {img.name}: {e}")


def lock_image(obj):
    return bpy.data.images.get(LOCK_PREFIX + obj.name)


def locked(obj):
    """The object's locked texels as (RES, RES) 0-1, or None."""
    img = lock_image(obj)
    if img is None:
        return None
    a = vc.image_to_array(img)[..., 0]
    return a if a.shape == (RES, RES) else vei.resize(a[..., None], RES, RES)[..., 0]


def _write_lock(obj, lock):
    img = lock_image(obj)
    if img is None or tuple(img.size) != (RES, RES):
        if img is not None:
            bpy.data.images.remove(img)
        img = bpy.data.images.new(LOCK_PREFIX + obj.name, RES, RES, alpha=False)
        img.colorspace_settings.name = "Non-Color"
    px = np.ones((RES, RES, 4), np.float32)
    px[..., 0] = px[..., 1] = px[..., 2] = np.clip(lock, 0, 1)
    img.pixels.foreach_set(px.ravel())
    img.update()
    _keep(img)


def lock(obj, area):
    """Add an area ((RES, RES) 0-1) to the object's locked texels."""
    cur = locked(obj)
    _write_lock(obj, area if cur is None else np.maximum(cur, area))


def locked_share(obj):
    """Share of the surface's texels that are locked (0-1)."""
    cur = locked(obj)
    if cur is None:
        return 0.0
    ys, xs, _, _ = texel_points(mesh_arrays(obj))
    return float((cur[ys, xs] > 0.5).mean())


def style_images(obj):
    return [img for img in bpy.data.images
            if img.name.startswith(STYLE_PREFIX) and img.get("rex_obj") == obj.name]


def pin_view(context, obj, view):
    """Keep a flat render of this view as a style reference and lock the surface it sees well."""
    mesh = mesh_arrays(obj)
    raster = rasterize(view, mesh)
    color, _ = render_view(view, mesh, textures_for(obj), None, ss=1, raster=raster)
    a = color[..., 3:4]
    flat = np.concatenate([color[..., :3] * a + BACKGROUND * (1 - a), np.ones_like(a)], axis=-1)
    h, w = flat.shape[:2]
    k = 1
    while bpy.data.images.get(f"{STYLE_PREFIX}{obj.name}_{k}") is not None:
        k += 1
    img = bpy.data.images.new(f"{STYLE_PREFIX}{obj.name}_{k}", w, h, alpha=True)
    img.pixels.foreach_set(np.ascontiguousarray(flat, np.float32).ravel())
    img.update()
    img["rex_obj"] = obj.name
    img["rex_dir"] = [float(c) for c in view["fwd"]]
    _keep(img)

    ys, xs, P, N = texel_points(mesh)
    seen = np.zeros((RES, RES), np.float32)
    np.maximum.at(seen, (ys, xs), _seen_well(P, N, view, raster[0]).astype(np.float32))
    lock(obj, seen)
    return img


def clear_style(obj):
    """Remove the object's style pins and locks."""
    n = 0
    for img in style_images(obj) + [lock_image(obj)]:
        if img is not None:
            bpy.data.images.remove(img)
            n += 1
    return n


def _style_refs(obj, view):
    """PNG bytes of the pinned style views, the ones looking most like this view first."""
    fwd = np.asarray(view["fwd"], np.float64)
    pins = sorted(style_images(obj), key=lambda img: -float(np.dot(fwd, img.get("rex_dir", (0, 0, 0)))))
    refs = []
    for img in pins[:MAX_STYLE_REFS]:
        arr = vc.image_to_array(img)
        h, w = arr.shape[:2]
        f = min(1.0, SEND_SIZE / max(w, h))
        refs.append(vc.png_bytes(vei.resize(arr, max(1, round(w * f)), max(1, round(h * f)))))
    return refs


# ---------------------------------------------------------------------------
# Plan: the region, its blend margin, and the cameras
# ---------------------------------------------------------------------------

def region_mask(obj, mesh, view, angle, limit_to_mask=False):
    """(RES, RES) 1 where the texel is inside the view and its surface faces the camera within `angle` degrees,
    seen or hidden, and is not locked."""
    ys, xs, P, N = texel_points(mesh)
    xy, d = project(view, P)
    inside = (xy[:, 0] >= 0) & (xy[:, 0] < view["w"]) & (xy[:, 1] >= 0) & (xy[:, 1] < view["h"]) & (d > 0)
    facing = (N * _to_eye(view, P)).sum(1) > np.cos(np.radians(angle))
    region = np.zeros((RES, RES), np.float32)
    region[ys[inside & facing], xs[inside & facing]] = 1.0
    region = (vei.blur(region, 1) > 0.3).astype(np.float32)  # close single-texel holes between triangles
    cur = locked(obj)
    if cur is not None:
        region *= cur < 0.5
    if limit_to_mask:
        img = surface_mask.get_mask(obj)
        if img is None:
            raise RuntimeError("Only Painted Mask is on, but there is no painted mask")
        painted = surface_mask.mask_array(img)
        region *= vei.resize(painted[..., None], RES, RES)[..., 0] >= 0.5
    return region


def _every(n, k):
    return np.linspace(0, n - 1, k).astype(int) if n > k else slice(None)


def plan(obj, view, props, log=print):
    """Everything a refine needs before its first request. `view` is the user's view (viewport_view)."""
    t0 = time.time()
    mesh = mesh_arrays(obj)
    core = region_mask(obj, mesh, view, props.refine_angle, props.refine_limit_mask)
    ys, xs, Pt, Nt = texel_points(mesh)
    sel = core[ys, xs] > 0.5
    P, N = Pt[sel][_every(int(sel.sum()), 40000)], Nt[sel][_every(int(sel.sum()), 40000)]
    if len(P) < 50:
        raise RuntimeError("Nothing to refine here: what this view faces is locked or off screen. "
                           "Orbit to another side, or Clear the style pins")
    t1 = time.time()
    sd, uv_mask = surface_mask.signed_distance(mesh, core, props.mask_margin)
    t2 = time.time()
    raster = rasterize(view, mesh)
    seen = _seen_well(P, N, view, raster[0]) >= 0.5
    views, coverage = [view], float(seen.mean())
    hidden = ~seen
    t3 = time.time()
    if props.refine_views > 0 and hidden.mean() > MIN_HIDDEN:
        Ph, Nh = P[hidden], N[hidden]
        size = np.linalg.norm(np.ptp(mesh["p"].reshape(-1, 3), axis=0))
        centre, radius = grid_views.frame(Ph, context=1.3, min_radius=size * 0.08)
        dist = radius / np.sin(np.radians(FOV) / 2)
        dirs, cov = grid_views.choose_visible_views(mesh, Ph, Nh, centre, dist, FOV, props.refine_views,
                                                    surface=Pt[_every(len(Pt), 250000)])
        views += [look_at_view(centre, d, dist, FOV, TILE) for d in dirs]
        coverage += cov * float(hidden.mean())
    log(f"[view edit] refine plan: region {t1 - t0:.1f} s, margin {t2 - t1:.1f} s, view {t3 - t2:.1f} s, "
        f"crevice views {time.time() - t3:.1f} s")
    return dict(views=views, uv_mask=uv_mask, sd=sd, core=core, texel=surface_mask.texel_size(mesh, RES),
                coverage=coverage, refs=_style_refs(obj, view), strength=props.refine_strength,
                step=0, done_views=[], zbufs=[], raster0=raster)


# ---------------------------------------------------------------------------
# Steps (same shape as view_edit_sequential: next_request / finish_step)
# ---------------------------------------------------------------------------

def _surface(mesh, raster):
    """Per pixel of a rasterised view: depth, hit mask, world position, normal."""
    zbuf, tid, bc = raster
    hit = tid >= 0
    P = np.zeros(tid.shape + (3,), np.float64)
    N = np.zeros(tid.shape + (3,), np.float64)
    t = tid[hit]
    P[hit] = np.einsum('nk,nkc->nc', bc[hit], mesh["p"][t])
    n = np.einsum('nk,nkc->nc', bc[hit], mesh["n"][t])
    N[hit] = n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)
    return zbuf, hit, P, N


def next_request(s, obj):
    """The request for the next view that still has something to add, or None when all are done."""
    mesh = mesh_arrays(obj)
    textures = textures_for(obj)
    while s["step"] < len(s["views"]):
        step = s["step"]
        view = s["views"][step]
        raster = s.pop("raster0", None) if step == 0 else None
        raster = raster or rasterize(view, mesh)
        color, smask = render_view(view, mesh, textures, s["uv_mask"], ss=1, raster=raster)
        zbuf, hit, P, N = _surface(mesh, raster)
        covered = np.zeros(hit.shape, np.float32)
        for pv, pz in zip(s["done_views"], s["zbufs"]):
            covered[hit] = np.maximum(covered[hit], _seen_well(P[hit], N[hit], pv, pz))
        new = smask * (1.0 - covered)
        if step > 0 and (new > 0.5).sum() < MIN_NEW * max((smask > 0.5).sum(), 1):
            s["step"] += 1
            continue
        if step == 0 and (smask > 0.5).sum() < 50:
            # the region is all hidden from the user's view: the crevice views do the work
            s["done_views"].append(view)
            s["zbufs"].append(zbuf)
            s["step"] += 1
            continue
        # overlap: a crevice view's mask reaches a little into what earlier views painted, so the join is redrawn
        edit_area = np.clip(vei.blur(new, 8 if step else 3) * 3, 0, 1) * (smask > 0.02)
        sq, side, box = vei.to_square(color)
        a = sq[..., 3:4]
        flat = np.concatenate([sq[..., :3] * a + BACKGROUND * (1 - a), np.ones_like(a)], axis=-1)
        api = vei.api_mask(edit_area, side, box)
        t = (1.0 - api[..., 3:4]) * 0.6
        marked = flat.copy()
        marked[..., :3] = flat[..., :3] * (1 - t) + np.array([1.0, 0.0, 0.0], np.float32) * t
        s.update(zbuf_current=zbuf, tile=color, smask=edit_area, square=(side, box))
        n = min(SEND_SIZE, side)
        return dict(prompt=_prompt(step, bool(s["refs"]), s["strength"]),
                    image_png=vc.png_bytes(vei.resize(flat, n, n)), mask_png=vc.png_bytes(vei.resize(api, n, n)),
                    refs=[vc.png_bytes(vei.resize(marked, n, n))] + s["refs"], preview=marked)
    return None


def finish_step(s, answer):
    """The edit for the step just answered; moves on to the next view."""
    side, box = s["square"]
    cut = vei.from_square(answer, side, box)
    aligned = vei.align_answer(s["tile"], cut, s["smask"])
    e = aligned.copy()
    e[..., 3] = s["smask"] * cut[..., 3]
    view = s["views"][s["step"]]
    s["done_views"].append(view)
    s["zbufs"].append(s["zbuf_current"])
    s["step"] += 1
    return view, e, aligned
