"""Sequential surface view edits: one view at a time around a mask painted on the mesh.

Each step renders the next camera from the texture as the earlier steps left it, and masks only the part of the
painted area the earlier views did not already see well (plus an overlap band), so the model continues what is
there instead of starting again. Slower than the grid (one request per view) but every view gets a full image.

Main thread (reads the mesh and images).
"""
import numpy as np

from . import view_capture as vc
from . import view_edit_image as vei
from .mesh_raster import mesh_arrays, render_view, rasterize, project
from .view_edit_grid import textures_for, cameras, BACKGROUND

TILE = 1024
COVERED_ANGLE = 50.0   # a surface point counts as done once an earlier view saw it within this angle
MIN_NEW = 0.03         # skip a view that would add less than this share of the masked area it sees

PROMPT = (
    "Inpaint: change only the masked (transparent in the mask) area of the first image, as the instruction says. "
    "The first image is an unlit, flat-colour render of a 3D model's colour texture. Part of the area to change may "
    "already have been repainted (it shows around the mask): continue that work seamlessly into the masked area, "
    "matching its shapes, colours and details exactly. Keep it unlit: no shading, shadows, highlights, reflections "
    "or lighting. Match the existing texture's art style, colours and level of detail, and follow the surface's "
    "perspective. Fill the whole masked area: never leave it empty, black or transparent. Keep everything outside "
    "the masked area, the plain grey background and the framing exactly the same. The second image is the same "
    "view with the area to change tinted red: put the new content exactly there, and do not draw the red tint."
)


def plan(obj, count=4, margin=0.0):
    """Cameras for the object's painted mask (plus its blend margin), the first one seeing it best."""
    cam = cameras(obj, count, margin, TILE)
    return dict(views=cam["views"], uv_mask=cam["uv_mask"], sd=cam["sd"], texel=cam["texel"], step=0,
                done_views=[], zbufs=[], coverage=cam["coverage"])


def _surface(view, mesh):
    """Per pixel of the view: hit mask, world position, normal."""
    zbuf, tid, bc = rasterize(view, mesh)
    hit = tid >= 0
    P = np.zeros(tid.shape + (3,), np.float64)
    N = np.zeros(tid.shape + (3,), np.float64)
    t = tid[hit]
    P[hit] = np.einsum('nk,nkc->nc', bc[hit], mesh["p"][t])
    n = np.einsum('nk,nkc->nc', bc[hit], mesh["n"][t])
    N[hit] = n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)
    return zbuf, hit, P, N


def _seen_well(P, N, view, zbuf):
    """How well an earlier view saw each point (0-1): visible there and facing it."""
    xy, d = project(view, P)
    x = np.clip(xy[:, 0].astype(int), 0, view["w"] - 1)
    y = np.clip(xy[:, 1].astype(int), 0, view["h"] - 1)
    inside = (xy[:, 0] >= 0) & (xy[:, 0] < view["w"]) & (xy[:, 1] >= 0) & (xy[:, 1] < view["h"]) & (d > 0)
    visible = inside & (d - zbuf[y, x] < 0.01)
    to_eye = view["eye"] - P
    to_eye /= np.linalg.norm(to_eye, axis=1, keepdims=True) + 1e-12
    facing = (N * to_eye).sum(1)
    c = np.cos(np.radians(COVERED_ANGLE))
    return visible * np.clip((facing - c * 0.8) / (c * 0.2), 0, 1)


def next_request(s, obj):
    """The request for the next view that still has something to add, or None when all are done."""
    mesh = mesh_arrays(obj)
    textures = textures_for(obj)
    while s["step"] < len(s["views"]):
        view = s["views"][s["step"]]
        color, smask = render_view(view, mesh, textures, s["uv_mask"], ss=1)
        zbuf, hit, P, N = _surface(view, mesh)
        covered = np.zeros(hit.shape, np.float32)
        for pv, pz in zip(s["done_views"], s["zbufs"]):
            covered[hit] = np.maximum(covered[hit], _seen_well(P[hit], N[hit], pv, pz))
        new = smask * (1.0 - covered)
        if s["step"] > 0 and (new > 0.5).sum() < MIN_NEW * max((smask > 0.5).sum(), 1):
            s["step"] += 1
            continue
        # overlap: let the mask reach a little into what earlier views painted, so the join is redrawn
        edit_area = np.clip(vei.blur(new, 8) * 3, 0, 1) * (smask > 0.02)
        s["zbuf_current"] = zbuf
        s["tile"], s["smask"] = color, edit_area
        flat = np.concatenate([color[..., :3] * color[..., 3:4] + BACKGROUND * (1 - color[..., 3:4]),
                               np.ones_like(color[..., 3:4])], axis=-1)
        api = np.ones(flat.shape, np.float32)
        api[..., 3] = 1.0 - edit_area
        t = edit_area[..., None] * 0.6
        marked = flat.copy()
        marked[..., :3] = flat[..., :3] * (1 - t) + np.array([1.0, 0.0, 0.0], np.float32) * t
        return dict(prompt=PROMPT, image_png=vc.png_bytes(flat), mask_png=vc.png_bytes(api),
                    refs=[vc.png_bytes(marked)], preview=marked)
    return None


def finish_step(s, answer):
    """The edit for the step just answered; moves on to the next view."""
    cut = vei.resize(answer, TILE, TILE)
    aligned = vei.align_answer(s["tile"], cut, s["smask"])
    e = aligned.copy()
    e[..., 3] = s["smask"] * cut[..., 3]
    view = s["views"][s["step"]]
    s["done_views"].append(view)
    s["zbufs"].append(s["zbuf_current"])
    s["step"] += 1
    return view, e, aligned
