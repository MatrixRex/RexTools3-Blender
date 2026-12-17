"""AI Texturing layers: lookup, add / delete, result images and the paint state.

Layers live on Object.rex_ai_tex.layers (index 0 = top). Collection items go stale after add / remove / move:
keep the uid and use `find`. Result / mask / view images are generated images; they are packed on save.
Main thread only (uses bpy).
"""
import uuid
import numpy as np
import bpy
from bpy.app.handlers import persistent

PREFIX = "AITex_"
CAM_COLLECTION = "AITex Cameras"

PAINT = {}  # saved Texture Paint state while a mask is being painted (see operators/ai_tex_mask_ops)


def new_uid():
    return uuid.uuid4().hex[:8]


def find(uid):
    """(object, layer, index) of the layer with this uid, or None. Do not keep the layer across edits."""
    for obj in bpy.data.objects:
        layers = obj.rex_ai_tex.layers
        for i, layer in enumerate(layers):
            if layer.uid == uid:
                return obj, layer, i
    return None


def active_layer(obj):
    ai = obj.rex_ai_tex
    return ai.layers[ai.active_index] if 0 <= ai.active_index < len(ai.layers) else None


def layers_below(obj, uid):
    """The layers under this one (index 0 is the top). Use them straight away."""
    layers = obj.rex_ai_tex.layers
    idx = next((i for i, l in enumerate(layers) if l.uid == uid), None)
    return [] if idx is None else [layers[i] for i in range(idx + 1, len(layers))]


def painting(context):
    return context.mode == 'PAINT_TEXTURE' and bool(PAINT.get("on"))


def _array(img):
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    return px.reshape(h, w, 4)


def add_layer(obj, camera, mask_res):
    """A new top layer with its mask (white). Returns its uid."""
    uid = new_uid()
    mask = bpy.data.images.new(f"{PREFIX}Mask_{uid}", mask_res, mask_res, alpha=False)
    mask.generated_color = (1.0, 1.0, 1.0, 1.0)
    mask.colorspace_settings.name = "Non-Color"
    layers = obj.rex_ai_tex.layers
    used = {l.name for l in layers}
    n = 1
    while f"Projection {n}" in used:
        n += 1
    layer = layers.add()
    layer.uid = uid
    layer.name = f"Projection {n}"
    layer.camera = camera
    layer.mask = mask
    layers.move(len(layers) - 1, 0)  # every item reference is stale now
    obj.rex_ai_tex.active_index = 0
    return uid


def _result_index(layer, base_img):
    for i, r in enumerate(layer.results):
        if r.base == base_img:
            return i
    return -1


def result_for(layer, base_img):
    """The projected result image for this base texture, or None."""
    i = _result_index(layer, base_img)
    return layer.results[i].image if i >= 0 else None


def write_result(layer, base_img, oy, ox, rgb, a):
    """Store the projection of `base_img` (rgb / alpha cover the box starting at (oy, ox)) in the layer."""
    w, h = base_img.size
    name = f"{PREFIX}Res_{layer.uid}_{base_img.name}"
    img = bpy.data.images.get(name)
    if img is not None and tuple(img.size) != (w, h):
        bpy.data.images.remove(img)
        img = None
    if img is None:
        img = bpy.data.images.new(name, w, h, alpha=True)
        img.alpha_mode = 'STRAIGHT'
        img.colorspace_settings.name = base_img.colorspace_settings.name
    px = np.zeros((h, w, 4), np.float32)
    bh, bw = a.shape
    px[oy:oy + bh, ox:ox + bw, :3] = rgb
    px[oy:oy + bh, ox:ox + bw, 3] = a
    img.pixels.foreach_set(px.ravel())
    img.update()
    if _result_index(layer, base_img) < 0:
        item = layer.results.add()
        item.base = base_img
        item.image = img
    else:
        layer.results[_result_index(layer, base_img)].image = img
    return img


def drop_result(layer, base_img):
    i = _result_index(layer, base_img)
    if i < 0:
        return
    img = layer.results[i].image
    layer.results.remove(i)
    if img is not None:
        bpy.data.images.remove(img)


def write_view_image(layer, arr):
    """The aligned answer (SIZE x SIZE, alpha = silhouette), kept for Re-project."""
    h, w = arr.shape[:2]
    name = f"{PREFIX}View_{layer.uid}"
    img = bpy.data.images.get(name)
    if img is not None and tuple(img.size) != (w, h):
        bpy.data.images.remove(img)
        img = None
    if img is None:
        img = bpy.data.images.new(name, w, h, alpha=True)
        img.alpha_mode = 'STRAIGHT'
    img.pixels.foreach_set(np.ascontiguousarray(arr, np.float32).ravel())
    img.update()
    layer.view_image = img
    return img


def reset_mask(layer):
    """Show everything again (white)."""
    img = layer.mask
    if img is None:
        return
    img.pixels.foreach_set(np.ones(img.size[0] * img.size[1] * 4, np.float32))
    img.update()


def delete_layer(obj, uid):
    """Remove a layer with its camera and images. The caller rebuilds the material nodes."""
    found = find(uid)
    if found is None:
        return
    _, layer, idx = found
    imgs = [layer.mask, layer.view_image] + [r.image for r in layer.results]
    cam = layer.camera
    obj.rex_ai_tex.layers.remove(idx)
    ai = obj.rex_ai_tex
    ai.active_index = max(0, min(ai.active_index, len(ai.layers) - 1))
    for img in imgs:
        if img is not None and img.name in bpy.data.images:
            bpy.data.images.remove(img)
    if cam is not None and cam.name in bpy.data.objects:
        data = cam.data
        bpy.data.objects.remove(cam)
        if data is not None and data.users == 0:
            bpy.data.cameras.remove(data)


@persistent
def _pack(*_args):
    for img in bpy.data.images:
        if img.name.startswith(PREFIX) and img.is_dirty:
            try:
                img.pack()
            except Exception as e:
                print(f"[AI Texturing] could not pack {img.name}: {e}")


def register():
    if _pack not in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.append(_pack)


def unregister():
    if _pack in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(_pack)
