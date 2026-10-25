"""Surface (grid) view edits: the mask is painted on the mesh, cameras are placed around it, and all views go to
Thundercloud in one 2x2 grid image so the model paints them together and keeps them consistent.

Main thread (reads the mesh and images).
"""
import numpy as np
import bpy

from . import view_capture as vc
from . import view_edit_image as vei
from . import grid_views
from . import surface_mask
from . import edit_layer
from .mesh_raster import mesh_arrays, look_at_view, render_view

TILE = 768        # render size of one view (the answer has roughly 600 px per tile)
SEND_SIDE = 1536  # the grid is sent at this size
FOV = 30.0
BACKGROUND = 0.5

PROMPT = (
    "The first image is a 2x2 grid of {n} views of the same 3D object, separated by grey gutters{empty}. Each tile "
    "is an unlit, flat-colour render of the object's colour texture from a different camera angle around the same "
    "area of its surface. Inpaint only the masked area of each tile (the second image shows it tinted red), as the "
    "instruction says. Every tile shows the same physical surface, so the new content must be one and the same "
    "thing seen from those angles: the same shapes, sizes, positions on the surface, colours and details in every "
    "tile, following each tile's perspective. Keep it unlit: no shading, shadows, highlights, reflections or "
    "lighting. Match the existing texture's art style, colours and level of detail. Fill each masked area "
    "completely: never leave it empty, black or transparent, and do not draw the red tint. Keep everything outside "
    "the masked areas, the grey gutters and background, and the framing of every tile exactly the same."
)


MARGIN_NOTE = (
    " In the second image the red area is what to change. The yellow band around it is a transition: there, blend "
    "the new content into the existing texture, fading it out towards the band's outer edge so there is no hard "
    "border."
)


def textures_for(obj):
    """{material slot: pixels} of the object's base colour textures as they look now (with any edit layer)."""
    out, cache = {}, {}
    for slot, img in vc.target_images(obj).items():
        if img.name not in cache:
            p = bpy.context.scene.rex_view_edit_props
            cache[img.name] = edit_layer.composite(img, p.layer_opacity, p.edge_grow, p.edge_softness)
        out[slot] = cache[img.name]
    return out


def cameras(obj, count, margin, tile):
    """The painted mask widened by the blend margin, and cameras that see it. Shared by grid and sequential.

    Returns dict(mesh, painted, sd (signed distance to the painted edge), uv_mask (painted + margin fade), views,
    coverage)."""
    mask_img = surface_mask.get_mask(obj)
    if mask_img is None:
        raise RuntimeError("Paint a mask on the mesh first")
    painted = surface_mask.mask_array(mask_img)
    mesh = mesh_arrays(obj)
    sd, uv_mask = surface_mask.signed_distance(mesh, painted, margin)
    P, N = surface_mask.masked_surface(mesh, uv_mask)
    if len(P) < 10:
        raise RuntimeError("The surface mask is empty: paint the area to change")
    size = np.linalg.norm(np.ptp(mesh["p"].reshape(-1, 3), axis=0))
    centre, radius = grid_views.frame(P, min_radius=size * 0.08)
    dist = radius / np.sin(np.radians(FOV) / 2)
    dirs, coverage = grid_views.choose_visible_views(mesh, P, N, centre, dist, FOV, count)
    views = [look_at_view(centre, d, dist, FOV, tile) for d in dirs]
    texel = surface_mask.texel_size(mesh, painted.shape[0])
    return dict(mesh=mesh, painted=painted, sd=sd, uv_mask=uv_mask, views=views, coverage=coverage, texel=texel)


def build(obj, count=4, margin=0.0):
    """Cameras, renders and the grid request for the object's painted surface mask."""
    cam = cameras(obj, count, margin, TILE)
    mesh, uv_mask, views, coverage = cam["mesh"], cam["uv_mask"], cam["views"], cam["coverage"]

    textures = textures_for(obj)
    both = np.stack([uv_mask, cam["painted"]], axis=-1)
    tiles, smasks, cores = [], [], []
    for v in views:
        color, m = render_view(v, mesh, textures, both, ss=1)  # the grid is downscaled to send anyway
        tiles.append(color)
        smasks.append(m[..., 0])  # painted area + blend margin: what the model may change
        cores.append(m[..., 1])   # the painted area alone

    flat = [np.concatenate([t[..., :3] * t[..., 3:4] + BACKGROUND * (1 - t[..., 3:4]),
                            np.ones_like(t[..., 3:4])], axis=-1) for t in tiles]
    grid = grid_views.compose(flat, (BACKGROUND, BACKGROUND, BACKGROUND, 1.0))
    edit_area = [np.clip(vei.blur(m, 3) * 3, 0, 1) for m in smasks]  # a little wider than the paint
    mgrid = grid_views.compose([m[..., None] for m in edit_area], 0.0)[..., 0]
    api = np.ones(mgrid.shape + (4,), np.float32)
    api[..., 3] = 1.0 - mgrid
    # marked copy: the painted area red, the blend margin around it yellow
    core = grid_views.compose([np.clip(vei.blur(m, 2) * 2, 0, 1)[..., None] for m in cores], 0.0)
    ring = np.clip(mgrid[..., None] - core, 0, 1)
    marked = grid.copy()
    marked[..., :3] = grid[..., :3] * (1 - 0.6 * core - 0.45 * ring)         + np.array([1.0, 0.0, 0.0], np.float32) * 0.6 * core + np.array([1.0, 0.85, 0.0], np.float32) * 0.45 * ring

    n = min(SEND_SIDE, grid.shape[0])
    empty = ", the last tile is empty and unused" if count < 4 else ""
    return dict(
        views=views, tiles=tiles, smasks=smasks, uv_mask=uv_mask, count=count, coverage=coverage,
        sd=cam["sd"], texel=cam["texel"],
        prompt=PROMPT.format(n=count, empty=empty) + (MARGIN_NOTE if margin > 0 else ""),
        image_png=vc.png_bytes(vei.resize(grid, n, n)),
        mask_png=vc.png_bytes(vei.resize(api, n, n)),
        refs=[vc.png_bytes(vei.resize(marked, n, n))],
        preview=grid,
    )


def finish(s, answer):
    """Per-view edits from the grid answer: cut, align each tile to its render, alpha from the view's mask."""
    cuts = grid_views.cut(answer, TILE, s["count"])
    edits, shown = [], []
    for cut, base, smask in zip(cuts, s["tiles"], s["smasks"]):
        aligned = vei.align_answer(base, cut, smask)
        e = aligned.copy()
        e[..., 3] = np.clip(vei.blur(smask, 4) * 4, 0, 1) * cut[..., 3]
        edits.append(e)
        shown.append(aligned)
    return edits, shown
