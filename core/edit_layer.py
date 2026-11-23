"""Non-destructive view edits: the projected edit lives in its own image (one per edited texture), mixed over the
original in the material by temporary nodes. The original texture is only changed by `bake`.

Surface (mesh mask) edits also keep the signed distance to the painted edge as a float texture; a Map Range
node turns it into the mask edge, so Edge Grow / Edge Softness (and Opacity) are plain node values: instant.

A layer can also have a keep mask (UV space, white = keep, black = erased), painted on the mesh with Texture Paint
to remove bad parts of the projection before it is applied.

Layer images are generated images, so their pixels are packed into the .blend when it is saved.
"""
import numpy as np
import bpy
from bpy.app.handlers import persistent

from . import surface_mask

LAYER_PREFIX = "ViewEdit_Layer_"
SD_PREFIX = "ViewEdit_EdgeDist_"
KEEP_PREFIX = "ViewEdit_Keep_"
NODE_TEX = "ViewEdit_LayerTex"
NODE_MIX = "ViewEdit_LayerMix"
NODE_OPACITY = "ViewEdit_LayerOpacity"
NODE_SD = "ViewEdit_EdgeDist"
NODE_EDGE = "ViewEdit_Edge"
NODE_EDGE_MUL = "ViewEdit_EdgeMask"
NODE_KEEP = "ViewEdit_Keep"
NODE_KEEP_MUL = "ViewEdit_KeepMask"
_NODES = (NODE_OPACITY, NODE_EDGE_MUL, NODE_EDGE, NODE_SD, NODE_KEEP_MUL, NODE_KEEP, NODE_TEX)


def layer_name(base_name):
    return LAYER_PREFIX + base_name


def get_layer(base_name):
    return bpy.data.images.get(layer_name(base_name))


def get_sd(base_name):
    return bpy.data.images.get(SD_PREFIX + base_name)


def get_keep(base_name):
    return bpy.data.images.get(KEEP_PREFIX + base_name)


def ensure_keep(base_name, size):
    """The layer's keep mask, all white (nothing erased) when new."""
    img = get_keep(base_name)
    if img is None:
        img = bpy.data.images.new(KEEP_PREFIX + base_name, size, size, alpha=False)
        img.colorspace_settings.name = "Non-Color"
        reset_keep(img)
    return img


def reset_keep(img):
    """Keep everything again (white)."""
    img.pixels.foreach_set(np.ones(img.size[0] * img.size[1] * 4, np.float32))
    img.update()


def keep_array(base_name, w, h):
    """The keep mask resized to w x h (1 = keep), or None."""
    from .view_edit_image import resize
    img = get_keep(base_name)
    if img is None:
        return None
    return np.clip(resize(_image_array(img)[..., :1], w, h)[..., 0], 0, 1)


def _image_array(img):
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    return px.reshape(h, w, 4)


def write_layer(base_img, oy, ox, rgb, alpha):
    """Replace the layer of `base_img` with this edit: rgb/alpha cover the box starting at (oy, ox)."""
    w, h = base_img.size
    img = get_layer(base_img.name)
    if img is not None and tuple(img.size) != (w, h):
        bpy.data.images.remove(img)
        img = None
    if img is None:
        img = bpy.data.images.new(layer_name(base_img.name), w, h, alpha=True)
        img.alpha_mode = 'STRAIGHT'
        img.colorspace_settings.name = base_img.colorspace_settings.name
    px = np.zeros((h, w, 4), np.float32)
    bh, bw = alpha.shape
    px[oy:oy + bh, ox:ox + bw, :3] = rgb
    px[oy:oy + bh, ox:ox + bw, 3] = alpha
    img.pixels.foreach_set(px.ravel())
    img.update()
    return img


def write_sd(base_name, sd, reach, texel):
    """Keep the signed distance to the painted edge (metres, UV space) for the material's edge nodes."""
    h, w = sd.shape
    img = get_sd(base_name)
    if img is not None and tuple(img.size) != (w, h):
        bpy.data.images.remove(img)
        img = None
    if img is None:
        img = bpy.data.images.new(SD_PREFIX + base_name, w, h, alpha=False, float_buffer=True)
        img.colorspace_settings.name = "Non-Color"
        img.file_format = 'OPEN_EXR'  # packs as float
    px = np.ones((h, w, 4), np.float32)
    px[..., 0] = px[..., 1] = px[..., 2] = sd
    img.pixels.foreach_set(px.ravel())
    img.update()
    img["reach"], img["texel"] = float(reach), float(texel)
    return img


def remove_sd(base_name):
    img = get_sd(base_name)
    if img is not None:
        bpy.data.images.remove(img)


def edge_range(grow, softness, reach, texel):
    """Signed distances (metres) where the mask edge fades from full (lo) to nothing (hi).

    grow / softness are 0-1 fractions of `reach` (the blend margin): the edge moves out by grow x reach and
    fades over softness x reach, at least two texels wide (anti-aliased), pulled back inside `reach` (nothing
    was repainted beyond it)."""
    grow, softness = grow * reach, max(softness * reach, 2.0 * texel)
    lo, hi = grow - softness / 2, grow + softness / 2
    if reach > 0 and hi > reach:
        lo, hi = lo - (hi - reach), reach
    return lo, max(hi, lo + 1e-5)


def _edge(sd, lo, hi):
    t = np.clip((sd - lo) / (hi - lo), 0, 1)
    return 1.0 - t * t * (3 - 2 * t)


def composite(base_img, opacity=1.0, grow=0.0, softness=0.0):
    """The texture as it currently looks: base with its layer (if any) over it, edge and opacity applied."""
    from .view_edit_image import resize
    base = _image_array(base_img)
    layer = get_layer(base_img.name)
    if layer is None or tuple(layer.size) != tuple(base_img.size):
        return base
    ly = _image_array(layer)
    a = ly[..., 3] * opacity
    sd_img = get_sd(base_img.name)
    if sd_img is not None:
        h, w = a.shape
        sd = resize(_image_array(sd_img)[..., :1], w, h)[..., 0]
        a = a * _edge(sd, *edge_range(grow, softness, sd_img.get("reach", 0.0), sd_img.get("texel", 0.0)))
    keep = keep_array(base_img.name, a.shape[1], a.shape[0])
    if keep is not None:
        a = a * keep
    out = base.copy()
    out[..., :3] = base[..., :3] * (1 - a[..., None]) + ly[..., :3] * a[..., None]
    return out


# ---------------------------------------------------------------------------
# Material nodes
# ---------------------------------------------------------------------------

def _materials(obj):
    return [s.material for s in obj.material_slots if s.material and s.material.node_tree]


def _all_materials(obj):
    return _materials(obj) if obj else [m for m in bpy.data.materials if m.node_tree]


def set_opacity(value, obj=None):
    """Layer opacity, straight on the material nodes (instant: nothing is re-projected)."""
    for mat in _all_materials(obj):
        node = mat.node_tree.nodes.get(NODE_OPACITY)
        if node is not None:
            node.inputs[1].default_value = value


def set_edge(grow, softness, obj=None):
    """Edge Grow / Edge Softness, straight on the Map Range nodes (instant)."""
    for mat in _all_materials(obj):
        nt = mat.node_tree
        node, sd_node = nt.nodes.get(NODE_EDGE), nt.nodes.get(NODE_SD)
        if node is None or sd_node is None or sd_node.image is None:
            continue
        lo, hi = edge_range(grow, softness, sd_node.image.get("reach", 0.0), sd_node.image.get("texel", 0.0))
        node.inputs["From Min"].default_value = lo
        node.inputs["From Max"].default_value = hi


def add_nodes(obj, opacity=1.0, grow=0.0, softness=0.0):
    """Mix each base colour texture's layer over it, right before the BSDF's Base Color:
    layer alpha x edge mask (surface edits) x keep mask (if erased) x opacity."""
    from .view_capture import base_color_image
    for mat in _materials(obj):
        nt = mat.node_tree
        base = base_color_image(mat)
        layer = get_layer(base.name) if base else None
        sd_img = get_sd(base.name) if base else None
        keep_img = get_keep(base.name) if base else None
        if nt.nodes.get(NODE_MIX):
            built_with_edge = nt.nodes.get(NODE_SD) is not None
            built_with_keep = nt.nodes.get(NODE_KEEP) is not None
            if (nt.nodes.get(NODE_OPACITY) and built_with_edge == (sd_img is not None)
                    and built_with_keep == (keep_img is not None)):
                if sd_img is not None:
                    nt.nodes[NODE_SD].image = sd_img
                continue
            _remove_from(mat)  # different kind of edit, or nodes from an older version: rebuild
        bsdf = surface_mask._principled(mat)
        if layer is None or bsdf is None:
            continue
        active = nt.nodes.active
        sock = bsdf.inputs["Base Color"]
        src = sock.links[0].from_socket if sock.links else None
        x, y = bsdf.location
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.name = tex.label = NODE_TEX
        tex.image = layer
        tex.location = (x - 760, y + 300)
        alpha = tex.outputs["Alpha"]
        if sd_img is not None:
            sd = nt.nodes.new("ShaderNodeTexImage")
            sd.name = sd.label = NODE_SD
            sd.image = sd_img
            sd.interpolation = 'Linear'
            sd.location = (x - 760, y + 560)
            edge = nt.nodes.new("ShaderNodeMapRange")
            edge.name = edge.label = NODE_EDGE
            edge.data_type = 'FLOAT'
            edge.interpolation_type = 'SMOOTHSTEP'
            edge.clamp = True
            edge.inputs["To Min"].default_value = 1.0
            edge.inputs["To Max"].default_value = 0.0
            edge.location = (x - 560, y + 560)
            emul = nt.nodes.new("ShaderNodeMath")
            emul.name = emul.label = NODE_EDGE_MUL
            emul.operation = 'MULTIPLY'
            emul.location = (x - 380, y + 420)
            nt.links.new(sd.outputs["Color"], edge.inputs["Value"])
            nt.links.new(alpha, emul.inputs[0])
            nt.links.new(edge.outputs["Result"], emul.inputs[1])
            alpha = emul.outputs[0]
        if keep_img is not None:
            keep = nt.nodes.new("ShaderNodeTexImage")
            keep.name = keep.label = NODE_KEEP
            keep.image = keep_img
            keep.interpolation = 'Linear'
            keep.location = (x - 760, y + 820)
            kmul = nt.nodes.new("ShaderNodeMath")
            kmul.name = kmul.label = NODE_KEEP_MUL
            kmul.operation = 'MULTIPLY'
            kmul.location = (x - 380, y + 620)
            nt.links.new(alpha, kmul.inputs[0])
            nt.links.new(keep.outputs["Color"], kmul.inputs[1])
            alpha = kmul.outputs[0]
        mul = nt.nodes.new("ShaderNodeMath")
        mul.name = mul.label = NODE_OPACITY
        mul.operation = 'MULTIPLY'
        mul.inputs[1].default_value = opacity
        mul.location = (x - 220, y + 320)
        mix = nt.nodes.new("ShaderNodeMix")
        mix.name = mix.label = NODE_MIX
        mix.data_type = 'RGBA'
        mix.location = (x - 220, y + 120)
        nt.links.new(alpha, mul.inputs[0])
        nt.links.new(mul.outputs[0], mix.inputs[0])
        nt.links.new(tex.outputs["Color"], mix.inputs[7])
        if src is not None:
            nt.links.new(src, mix.inputs[6])
        else:
            mix.inputs[6].default_value = sock.default_value
        nt.links.new(mix.outputs[2], sock)
        nt.nodes.active = active  # keep Workbench / Texture Paint on the original texture
    set_edge(grow, softness, obj)


def _remove_from(mat):
    nt = mat.node_tree
    mix = nt.nodes.get(NODE_MIX)
    if mix is not None:
        surface_mask.bypass_mix(nt, mix)
    for node_name in _NODES:
        node = nt.nodes.get(node_name)
        if node is not None:
            nt.nodes.remove(node)


def remove_nodes(obj=None):
    for mat in _all_materials(obj):
        _remove_from(mat)


def layers_of(obj):
    """{base image name: layer image} for the object's textures that have a layer."""
    from .view_capture import target_images
    out = {}
    for img in target_images(obj).values():
        layer = get_layer(img.name)
        if layer is not None:
            out[img.name] = layer
    return out


def has_layer(obj):
    return bool(layers_of(obj))


def discard(obj):
    """Remove the object's edit layers and their nodes; the textures stay as they were."""
    remove_nodes(obj)
    for base_name, layer in layers_of(obj).items():
        bpy.data.images.remove(layer)
        remove_sd(base_name)
        if get_keep(base_name) is not None:
            bpy.data.images.remove(get_keep(base_name))


def bake(obj, opacity=1.0, grow=0.0, softness=0.0):
    """Write the layers into the original textures (destructive), then remove them. Returns the images changed."""
    changed = []
    for base_name in list(layers_of(obj)):
        base = bpy.data.images[base_name]
        out = composite(base, opacity, grow, softness)
        base.pixels.foreach_set(out.ravel())
        base.update()
        changed.append(base_name)
    discard(obj)
    return changed


# ---------------------------------------------------------------------------
# Keep layer pixels in the .blend
# ---------------------------------------------------------------------------

@persistent
def _pack_layers(*_args):
    for img in bpy.data.images:
        if img.name.startswith((LAYER_PREFIX, SD_PREFIX, KEEP_PREFIX, "ViewEdit_Style_", "ViewEdit_Locked_")) \
                and img.is_dirty:
            try:
                img.pack()
            except Exception as e:
                print(f"[View Edit] could not pack {img.name}: {e}")


def register():
    if _pack_layers not in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.append(_pack_layers)


def unregister():
    if _pack_layers in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(_pack_layers)
