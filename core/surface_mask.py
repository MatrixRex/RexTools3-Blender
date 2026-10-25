"""Surface masks for view edits: a UV-space mask image painted with Blender's Texture Paint, shown as a red
tint on the material while painting, and the masked surface as 3D points (for placing cameras).
"""
import numpy as np
import bpy

from .view_edit_image import blur
from .mesh_raster import bary

MASK_PREFIX = "ViewEdit_Mask_"
NODE_TEX = "ViewEdit_MaskTex"
NODE_MUL = "ViewEdit_MaskStrength"
NODE_MIX = "ViewEdit_MaskMix"
TINT = (1.0, 0.15, 0.1, 1.0)


def mask_name(obj):
    return MASK_PREFIX + obj.name


def get_mask(obj):
    return bpy.data.images.get(mask_name(obj))


def ensure_mask(obj, size):
    img = get_mask(obj)
    if img is None:
        img = bpy.data.images.new(mask_name(obj), size, size, alpha=False)
        img.generated_color = (0, 0, 0, 1)
        img.colorspace_settings.name = "Non-Color"
    return img


def reset_mask(img):
    """Clear the mask to black (nothing masked)."""
    w, h = img.size
    px = np.zeros((h, w, 4), np.float32)
    px[..., 3] = 1.0
    img.pixels.foreach_set(px.ravel())
    img.update()


def mask_array(img):
    """The mask as (H, W) float32, 0-1 (red channel), lightly softened."""
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    return np.clip(blur(px.reshape(h, w, 4)[..., 0], 1), 0, 1)


# ---------------------------------------------------------------------------
# Red tint preview: temporary nodes between the base colour and the BSDF
# ---------------------------------------------------------------------------

def _principled(mat):
    if not mat or not mat.use_nodes or not mat.node_tree:
        return None
    return next((n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)


def add_preview(obj, mask_img):
    for slot in obj.material_slots:
        mat = slot.material
        bsdf = _principled(mat)
        if bsdf is None or mat.node_tree.nodes.get(NODE_MIX):
            continue
        nt = mat.node_tree
        sock = bsdf.inputs["Base Color"]
        src = sock.links[0].from_socket if sock.links else None
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.name = tex.label = NODE_TEX
        tex.image = mask_img
        tex.interpolation = 'Linear'
        mul = nt.nodes.new("ShaderNodeMath")
        mul.name = mul.label = NODE_MUL
        mul.operation = 'MULTIPLY'
        mul.inputs[1].default_value = 0.6
        mix = nt.nodes.new("ShaderNodeMix")
        mix.name = mix.label = NODE_MIX
        mix.data_type = 'RGBA'
        mix.inputs[7].default_value = TINT  # B colour
        x, y = bsdf.location
        tex.location, mul.location, mix.location = (x - 700, y - 400), (x - 420, y - 300), (x - 220, y - 150)
        nt.links.new(tex.outputs["Color"], mul.inputs[0])
        nt.links.new(mul.outputs[0], mix.inputs[0])
        if src is not None:
            nt.links.new(src, mix.inputs[6])  # A colour
        else:
            mix.inputs[6].default_value = sock.default_value
        nt.links.new(mix.outputs[2], sock)
        nt.nodes.active = tex  # Texture Paint's material mode paints the active image node


def bypass_mix(nt, mix):
    """Remove a colour Mix node, connecting whatever fed its A colour to everything its result fed."""
    a = mix.inputs[6]
    src = a.links[0].from_socket if a.links else None
    for link in list(mix.outputs[2].links):
        to = link.to_socket
        if src is not None:
            nt.links.new(src, to)
        elif hasattr(to, "default_value"):
            to.default_value = a.default_value
    nt.nodes.remove(mix)


def remove_preview(obj=None):
    """Remove the tint nodes (from obj's materials, or every material) and reconnect the base colour."""
    mats = [s.material for s in obj.material_slots] if obj else list(bpy.data.materials)
    for mat in mats:
        if not mat or not mat.node_tree:
            continue
        nt = mat.node_tree
        mix = nt.nodes.get(NODE_MIX)
        if mix is not None:
            bypass_mix(nt, mix)
        for name in (NODE_MUL, NODE_TEX):
            n = nt.nodes.get(name)
            if n is not None:
                nt.nodes.remove(n)


# ---------------------------------------------------------------------------
# Masked surface as points
# ---------------------------------------------------------------------------

def masked_surface(mesh, mask, threshold=0.5, max_points=40000):
    """World positions and normals of the masked surface, sampled at the mask's texel grid."""
    mh, mw = mask.shape
    pts, nrm = [], []
    for i in range(len(mesh["p"])):
        t = mesh["uv"][i] * (mw, mh)
        x0, y0 = np.floor(t.min(0)).astype(int)
        x1, y1 = np.ceil(t.max(0)).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, mw - 1), min(y1, mh - 1)
        if x0 > x1 or y0 > y1:
            continue
        sub = mask[y0:y1 + 1, x0:x1 + 1]
        if sub.max() < threshold:
            continue
        ys, xs = np.mgrid[y0:y1 + 1, x0:x1 + 1]
        b, _ = bary(t, xs + 0.5, ys + 0.5)
        if b is None:
            continue
        keep = (b >= -1e-6).all(0) & (sub >= threshold)
        if not keep.any():
            continue
        bk = b[:, keep].T
        pts.append(bk @ mesh["p"][i])
        nn = bk @ mesh["n"][i]
        nrm.append(nn / (np.linalg.norm(nn, axis=1, keepdims=True) + 1e-12))
    if not pts:
        return np.zeros((0, 3)), np.zeros((0, 3))
    P, N = np.concatenate(pts), np.concatenate(nrm)
    if len(P) > max_points:
        idx = np.linspace(0, len(P) - 1, max_points).astype(int)
        P, N = P[idx], N[idx]
    return P, N


# ---------------------------------------------------------------------------
# Signed distance from the painted edge, measured on the surface in 3D (so it crosses UV seams)
# ---------------------------------------------------------------------------

def signed_distance(mesh, painted, margin, step=2, max_sources=30000):
    """Distance (metres) from each texel to the painted edge: negative inside the painted area, positive
    outside. Only worked out within `margin` of the edge; further out it reads 2 x margin (-2 x margin deep
    inside). Computed on every `step`-th texel, scaled back up smoothly and lightly blurred.

    Returns (sd (H, W) float32, reach mask (H, W): 1 on the painted area fading to 0 at `margin` out, the area
    the model is asked to repaint).
    """
    from .view_edit_image import resize
    H, W = painted.shape
    coarse = _signed_distance(mesh, painted[::step, ::step], margin, max_sources)
    sd = blur(resize(coarse[..., None], W, H)[..., 0], 1)
    if margin > 0:
        reach = np.clip(1.0 - sd / margin, 0, 1)
    else:
        reach = (sd <= 0).astype(np.float32)
    return sd.astype(np.float32), reach.astype(np.float32)


def texel_size(mesh, resolution):
    """Typical size on the surface (metres) of one texel of a `resolution` texture."""
    p, uv = mesh["p"], mesh["uv"]
    world = np.linalg.norm(p[:, 1] - p[:, 0], axis=1)
    tex = np.linalg.norm(uv[:, 1] - uv[:, 0], axis=1) * resolution
    ok = tex > 1e-6
    return float(np.median(world[ok] / tex[ok])) if ok.any() else 0.0


def _kdtree(points, max_points):
    from mathutils.kdtree import KDTree
    if len(points) > max_points:
        points = points[np.linspace(0, len(points) - 1, max_points).astype(int)]
    tree = KDTree(len(points))
    for k, p in enumerate(points):
        tree.insert(p, k)
    tree.balance()
    return tree


def _signed_distance(mesh, painted, margin, max_sources):
    mh, mw = painted.shape
    far = 2.0 * max(margin, 1e-3)
    inside_map = painted >= 0.5
    sd = np.where(inside_map, -far, far).astype(np.float32)
    P_in, _ = masked_surface(mesh, painted, max_points=max_sources)
    if not len(P_in):
        return sd
    near_painted = _kdtree(P_in, max_sources)
    # every texel on triangles within reach of the painted area
    ky_all, kx_all, pts_all = [], [], []
    for i in range(len(mesh["p"])):
        tp = mesh["p"][i]
        size = np.linalg.norm(tp - tp.mean(0), axis=1).max()
        if near_painted.find(tp.mean(0))[2] > margin + size:
            continue
        t = mesh["uv"][i] * (mw, mh)
        x0, y0 = np.floor(t.min(0)).astype(int)
        x1, y1 = np.ceil(t.max(0)).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, mw - 1), min(y1, mh - 1)
        if x0 > x1 or y0 > y1:
            continue
        ys, xs = np.mgrid[y0:y1 + 1, x0:x1 + 1]
        b, alt = bary(t, xs + 0.5, ys + 0.5)
        if b is None:
            continue
        keep = (b * alt[:, None, None]).min(0) >= -1.5  # a little past the triangle's edge: no gaps at seams
        if not keep.any():
            continue
        ky_all.append(ys[keep])
        kx_all.append(xs[keep])
        pts_all.append(np.clip(b[:, keep], -0.5, 1.5).T @ tp)
    if not ky_all:
        return sd
    ky, kx, pts = np.concatenate(ky_all), np.concatenate(kx_all), np.concatenate(pts_all)
    inside = inside_map[ky, kx]
    out_pts = pts[~inside]
    d_out = np.fromiter((near_painted.find(p)[2] for p in out_pts), np.float32, len(out_pts))
    sd[ky[~inside], kx[~inside]] = np.minimum(d_out, far)
    border = out_pts[d_out < margin * 0.5 + 1e-4] if margin > 0 else out_pts
    if len(border) and inside.any():
        near_outside = _kdtree(border, max_sources)
        in_pts = pts[inside]
        d_in = np.fromiter((near_outside.find(p)[2] for p in in_pts), np.float32, len(in_pts))
        sd[ky[inside], kx[inside]] = -np.minimum(d_in, far)
    return sd
