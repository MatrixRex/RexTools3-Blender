"""AI Texturing material nodes: one Mix chain per material, bottom layer first, right before the BSDF's Base
Color (above anything already there, such as View Edit's mix). Each layer: result colour mixed over the previous
colour by result alpha x UV mask x opacity.

Also the CPU composite (what the chain looks like) used for rendering the layers below and for baking.
"""
import numpy as np
import bpy

from . import view_capture as vc
from . import surface_mask
from . import view_edit_image as vei
from . import ai_tex_layers as lay

PREFIX = lay.PREFIX


def _mats(obj):
    seen, out = set(), []
    for slot in obj.material_slots:
        m = slot.material
        if m and m.node_tree and m.name not in seen:
            seen.add(m.name)
            out.append(m)
    return out


def strip(mat):
    nt = mat.node_tree
    for node in [n for n in nt.nodes if n.name.startswith(PREFIX + "Mix_")]:
        surface_mask.bypass_mix(nt, node)
    for node in [n for n in nt.nodes if n.name.startswith(PREFIX)]:
        nt.nodes.remove(node)


def _opacity_value(layer):
    return layer.opacity if layer.visible else 0.0


def _tex(nt, name, image, loc):
    n = nt.nodes.new("ShaderNodeTexImage")
    n.name = n.label = name
    n.image = image
    n.interpolation = 'Linear'
    n.location = loc
    return n


def _math(nt, name, loc):
    n = nt.nodes.new("ShaderNodeMath")
    n.name = n.label = name
    n.operation = 'MULTIPLY'
    n.location = loc
    return n


def rebuild(obj):
    """Rebuild the AITex node chain of every material of obj from its layers."""
    layers = obj.rex_ai_tex.layers
    for mat in _mats(obj):
        nt = mat.node_tree
        active = nt.nodes.active
        strip(mat)
        base = vc.base_color_image(mat)
        bsdf = surface_mask._principled(mat)
        if base is not None and bsdf is not None:
            sock = bsdf.inputs["Base Color"]
            prev = sock.links[0].from_socket if sock.links else None
            default = tuple(sock.default_value)
            x, y = bsdf.location
            built = 0
            for layer in reversed(list(layers)):
                res = lay.result_for(layer, base)
                if res is None:
                    continue
                uid = layer.uid
                oy = y + 300 + built * 420
                tex = _tex(nt, f"{PREFIX}Tex_{uid}", res, (x - 1000, oy))
                mask = _tex(nt, f"{PREFIX}Mask_{uid}", layer.mask, (x - 1000, oy - 280))
                mm = _math(nt, f"{PREFIX}MaskMul_{uid}", (x - 700, oy))
                op = _math(nt, f"{PREFIX}Opacity_{uid}", (x - 520, oy))
                op.inputs[1].default_value = _opacity_value(layer)
                mix = nt.nodes.new("ShaderNodeMix")
                mix.name = mix.label = f"{PREFIX}Mix_{uid}"
                mix.data_type = 'RGBA'
                mix.location = (x - 300, oy)
                nt.links.new(tex.outputs["Alpha"], mm.inputs[0])
                nt.links.new(mask.outputs["Color"], mm.inputs[1])
                nt.links.new(mm.outputs[0], op.inputs[0])
                nt.links.new(op.outputs[0], mix.inputs[0])
                nt.links.new(tex.outputs["Color"], mix.inputs[7])
                if prev is not None:
                    nt.links.new(prev, mix.inputs[6])
                else:
                    mix.inputs[6].default_value = default
                prev = mix.outputs[2]
                built += 1
            if built:
                nt.links.new(prev, sock)
        if active is not None and active.name in nt.nodes:
            nt.nodes.active = active


def set_opacity(obj, layer):
    """Opacity / visibility straight on the Opacity nodes (instant)."""
    value = _opacity_value(layer)
    for mat in _mats(obj):
        node = mat.node_tree.nodes.get(f"{PREFIX}Opacity_{layer.uid}")
        if node is not None:
            node.inputs[1].default_value = value


def composite(base_img, layers):
    """The base texture with these layers (top to bottom) over it, as the node chain shows it. (H, W, 4)."""
    out = vc.image_to_array(base_img)
    h, w = out.shape[:2]
    for layer in reversed(list(layers)):
        if not layer.visible or layer.opacity <= 0:
            continue
        res = lay.result_for(layer, base_img)
        if res is None or tuple(res.size) != (w, h):
            continue
        r = vc.image_to_array(res)
        a = r[..., 3] * layer.opacity
        if layer.mask is not None:
            a = a * np.clip(vei.resize(vc.image_to_array(layer.mask)[..., :1], w, h)[..., 0], 0, 1)
        out[..., :3] = out[..., :3] * (1 - a[..., None]) + r[..., :3] * a[..., None]
    return out


def bake(obj):
    """Write the visible layers into the base textures, delete them (hidden ones stay). Returns image names."""
    layers = list(obj.rex_ai_tex.layers)
    visible = [l for l in layers if l.visible]
    changed, seen = [], set()
    for img in vc.target_images(obj).values():
        if img.name in seen:
            continue
        seen.add(img.name)
        if not any(lay.result_for(l, img) is not None for l in visible):
            continue
        img.pixels.foreach_set(composite(img, visible).ravel())
        img.update()
        changed.append(img.name)
    for uid in [l.uid for l in visible]:
        lay.delete_layer(obj, uid)
    rebuild(obj)
    return changed
