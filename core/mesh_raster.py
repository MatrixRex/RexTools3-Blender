"""Software rasteriser for view edits: mesh arrays, look-at cameras, and renders of the textured mesh
(flat albedo, plus any UV-space mask) from a view.

Numpy on the CPU. Rendering this way (instead of an OpenGL render) uses exactly the same projection as the
decal projector, so what is sent and what is projected back always line up.
"""
import numpy as np
import bpy
from mathutils import Vector, Matrix

from .view_edit_image import sample_bilinear, _box_reduce


# ---------------------------------------------------------------------------
# Mesh
# ---------------------------------------------------------------------------

def mesh_arrays(obj):
    """World-space triangles: positions (T, 3, 3), corner normals (T, 3, 3), UVs (T, 3, 2), material slot (T,)."""
    dg = bpy.context.evaluated_depsgraph_get()
    oe = obj.evaluated_get(dg)
    me = oe.to_mesh()
    try:
        me.calc_loop_triangles()
        if not me.uv_layers:
            raise RuntimeError(f"'{obj.name}' has no UV map")
        nt = len(me.loop_triangles)
        tri = np.empty(nt * 3, np.int32)
        me.loop_triangles.foreach_get("loops", tri)
        tri = tri.reshape(-1, 3)
        mat = np.empty(nt, np.int32)
        me.loop_triangles.foreach_get("material_index", mat)
        lv = np.empty(len(me.loops), np.int32)
        me.loops.foreach_get("vertex_index", lv)
        co = np.empty(len(me.vertices) * 3, np.float32)
        me.vertices.foreach_get("co", co)
        uv_layer = next((l for l in me.uv_layers if l.active_render), me.uv_layers.active)
        uv = np.empty(len(me.loops) * 2, np.float32)
        uv_layer.data.foreach_get("uv", uv)
        cn = np.empty(len(me.loops) * 3, np.float32)
        me.corner_normals.foreach_get("vector", cn)
        M = np.array(oe.matrix_world, np.float64)
        Nm = np.array(oe.matrix_world.to_3x3().inverted().transposed(), np.float64)
    finally:
        oe.to_mesh_clear()
    wco = co.reshape(-1, 3) @ M[:3, :3].T + M[:3, 3]
    wn = cn.reshape(-1, 3) @ Nm.T
    wn /= np.linalg.norm(wn, axis=1, keepdims=True) + 1e-12
    return dict(p=wco[lv][tri], n=wn[tri], uv=uv.reshape(-1, 2)[tri], mat=mat)


def bary(t, xs, ys):
    """Barycentrics of points in 2D triangle t (3, 2) -> (3, ...), and the triangle's altitudes (3,)."""
    (x0, y0), (x1, y1), (x2, y2) = t
    den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    if abs(den) < 1e-14:
        return None, None
    b0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / den
    b1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / den
    e = np.array([np.hypot(x2 - x1, y2 - y1), np.hypot(x2 - x0, y2 - y0), np.hypot(x1 - x0, y1 - y0)])
    return np.stack([b0, b1, 1.0 - b0 - b1]), abs(den) / np.maximum(e, 1e-12)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

def look_at_view(target, direction, distance, fov_deg, size, near=0.001, far=1000.0):
    """A square perspective view looking at `target` from `target + direction * distance`."""
    d = Vector(direction).normalized()
    eye = Vector(target) + d * distance
    up = Vector((0, 0, 1)) if abs(d.z) < 0.95 else Vector((0, 1, 0))
    z = d  # the camera looks down its -Z, so +Z points back at the eye
    x = up.cross(z).normalized()
    y = z.cross(x)
    rot = Matrix(((x.x, y.x, z.x, 0), (x.y, y.y, z.y, 0), (x.z, y.z, z.z, 0), (0, 0, 0, 1)))
    cam = Matrix.Translation(eye) @ rot
    vm = np.array(cam.inverted(), np.float64)
    f = 1.0 / np.tan(np.radians(fov_deg) / 2.0)
    pm = np.array([[f, 0, 0, 0], [0, f, 0, 0],
                   [0, 0, (far + near) / (near - far), 2 * far * near / (near - far)],
                   [0, 0, -1, 0]], np.float64)
    return dict(w=size, h=size, pm=pm @ vm, vm=vm, persp=True,
                eye=np.array(eye, np.float64), fwd=-np.array(d, np.float64))


def project(view, p):
    """World points (N, 3) -> view pixel xy (N, 2), view depth (N,)."""
    h = np.c_[p, np.ones(len(p))]
    clip = h @ view["pm"].T
    w = clip[:, 3:4]
    ndc = clip[:, :2] / np.where(np.abs(w) < 1e-9, 1e-9, w)
    xy = (ndc * 0.5 + 0.5) * (view["w"], view["h"])
    depth = -(h @ view["vm"].T)[:, 2]
    return xy, depth


# ---------------------------------------------------------------------------
# Rasterising a view
# ---------------------------------------------------------------------------

def rasterize(view, mesh, scale=1):
    """Nearest triangle per pixel. Returns zbuf (H, W), tri id (H, W, -1 = empty), perspective-correct
    barycentrics (H, W, 3). `scale` supersamples (the view's pixel grid times scale)."""
    W, H = view["w"] * scale, view["h"] * scale
    xy, d = project(view, mesh["p"].reshape(-1, 3))
    tri_xy = xy.reshape(-1, 3, 2) * scale
    tri_d = d.reshape(-1, 3)
    zbuf = np.full((H, W), np.inf, np.float64)
    tid = np.full((H, W), -1, np.int32)
    bc = np.zeros((H, W, 3), np.float32)
    for i, (t, dd) in enumerate(zip(tri_xy, tri_d)):
        if (dd <= 1e-6).any():
            continue
        x0, y0 = np.floor(t.min(0)).astype(int)
        x1, y1 = np.ceil(t.max(0)).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, W - 1), min(y1, H - 1)
        if x0 > x1 or y0 > y1:
            continue
        ys, xs = np.mgrid[y0:y1 + 1, x0:x1 + 1]
        b, _ = bary(t, xs + 0.5, ys + 0.5)
        if b is None:
            continue
        inside = (b >= -1e-6).all(0)
        if not inside.any():
            continue
        pb = b / dd[:, None, None]
        inv_z = pb.sum(0)
        z = 1.0 / np.maximum(inv_z, 1e-12)
        sub = zbuf[y0:y1 + 1, x0:x1 + 1]
        upd = inside & (z < sub)
        sub[upd] = z[upd]
        tid[y0:y1 + 1, x0:x1 + 1][upd] = i
        bc[y0:y1 + 1, x0:x1 + 1][upd] = (pb[:, upd] / inv_z[upd]).T
    return zbuf, tid, bc


def render_view(view, mesh, textures, uv_mask=None, ss=2, raster=None):
    """Flat albedo of the mesh from the view (straight alpha) and the UV mask as seen from it.

    textures: {material slot: (H, W, 4) array}. uv_mask: (H, W), or (H, W, C) for several masks at once.
    raster: an earlier rasterize(view, mesh, ss) result to reuse.
    Returns (color (h, w, 4), mask (h, w) / (h, w, C) or None).
    """
    _, tid, bc = raster if raster is not None else rasterize(view, mesh, ss)
    H, W = tid.shape
    color = np.zeros((H, W, 4), np.float32)
    mask = np.zeros((H, W) + uv_mask.shape[2:], np.float32) if uv_mask is not None else None
    hit = tid >= 0
    t = tid[hit]
    uv = np.einsum('nk,nkc->nc', bc[hit], mesh["uv"][t])
    slots = mesh["mat"][t]
    rgb = np.zeros((len(t), 3), np.float32)
    for slot, tex in textures.items():
        sel = slots == slot
        if sel.any():
            th, tw = tex.shape[:2]
            rgb[sel] = sample_bilinear(tex, (uv[sel, 0] % 1.0) * tw, (uv[sel, 1] % 1.0) * th)[:, :3]
    color[hit, :3] = rgb
    color[hit, 3] = 1.0
    if uv_mask is not None:
        mh, mw = uv_mask.shape[:2]
        mask[hit] = sample_bilinear(uv_mask, (uv[:, 0] % 1.0) * mw, (uv[:, 1] % 1.0) * mh)
    if ss > 1:
        color = _box_reduce(color, ss)
        a = color[..., 3:4]
        color[..., :3] = np.where(a > 1e-6, color[..., :3] / np.maximum(a, 1e-6), 0)  # un-premultiply
        if mask is not None:
            mask = _box_reduce(mask, ss)
    return color.astype(np.float32), mask
