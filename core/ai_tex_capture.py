"""AI Texturing capture: a square camera that matches the centre of the viewport, the flat render of the model
(with the layers below projected on it) that is sent, and the reference image.

Main thread only (uses bpy).
"""
import numpy as np
import bpy

from . import view_capture as vc
from . import view_edit_image as vei
from . import ai_tex_nodes
from . import ai_tex_layers as lay
from .mesh_raster import mesh_arrays, render_view

SIZE = 1024
BACKGROUND = 0.5


def viewport(context):
    """(context, region, region_3d, space) of the 3D Viewport the button was pressed in, or None."""
    area = context.area
    if area is None or area.type != 'VIEW_3D':
        return None
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    space = area.spaces.active
    if region is None or space.region_3d is None:
        return None
    return context, region, space.region_3d, space


def hide_camera(cam):
    """Projection cameras are data holders and view targets: keep them out of the viewport and unselectable."""
    cam.hide_render = True
    cam.hide_viewport = True
    cam.hide_select = True


def make_camera(scene, name, data=None):
    cam_data = data or bpy.data.cameras.new(name)
    cam = bpy.data.objects.new(name, cam_data)
    coll = bpy.data.collections.get(lay.CAM_COLLECTION) or bpy.data.collections.new(lay.CAM_COLLECTION)
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    coll.objects.link(cam)
    hide_camera(cam)
    return cam


def fit_square_to_view(cam, region, rv3d, space, scene=None):
    """Make `cam` see the centred square crop (side = the smaller region side) of the viewport."""
    scene = scene or bpy.context.scene
    if rv3d.view_perspective == 'CAMERA' and scene.camera is not None:
        src = scene.camera
        old = cam.data
        cam.data = src.data.copy()
        if old.users == 0:
            bpy.data.cameras.remove(old)
        cam.matrix_world = src.matrix_world.copy()
        return
    wm = rv3d.window_matrix
    w, h = region.width, region.height
    s = float(min(w, h))
    d = cam.data
    d.sensor_fit = 'AUTO'
    d.sensor_width = 36.0
    if rv3d.is_perspective:
        d.type = 'PERSP'
        d.lens = wm[0][0] * (w / s) * 18.0
        d.shift_x = wm[0][2] / 2.0 * (w / s)
        d.shift_y = wm[1][2] / 2.0 * (h / s)
    else:
        d.type = 'ORTHO'
        d.ortho_scale = 2.0 / (wm[0][0] * w / s)
        d.shift_x = -wm[0][3] / 2.0 * (w / s)
        d.shift_y = -wm[1][3] / 2.0 * (h / s)
    d.clip_start = space.clip_start
    d.clip_end = space.clip_end
    cam.matrix_world = rv3d.view_matrix.inverted()


def view_for(cam):
    return vc.view_from_camera(cam, SIZE, SIZE)


def snapshot(layer, view):
    layer.view_pm = np.asarray(view["pm"], np.float64).ravel().tolist()
    layer.view_vm = np.asarray(view["vm"], np.float64).ravel().tolist()
    layer.view_persp = bool(view["persp"])


def view_from_snapshot(layer):
    pm = np.array(layer.view_pm, np.float64).reshape(4, 4)
    vm = np.array(layer.view_vm, np.float64).reshape(4, 4)
    inv = np.linalg.inv(vm)
    return dict(w=SIZE, h=SIZE, pm=pm, vm=vm, persp=bool(layer.view_persp),
                eye=inv[:3, 3].copy(), fwd=-inv[:3, 2].copy())


def _default_colour(mat):
    bsdf = next((n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None) \
        if mat and mat.use_nodes and mat.node_tree else None
    if bsdf is not None:
        return tuple(bsdf.inputs["Base Color"].default_value)
    return (0.8, 0.8, 0.8, 1.0)


def textures(obj, below):
    """{material slot: pixels} as the model looks with the layers `below` applied. A slot without an image gets
    a 2x2 array of its Base Color (the sampler reads one texel past the first)."""
    targets = vc.target_images(obj)
    cache, out = {}, {}
    for i, slot in enumerate(obj.material_slots):
        img = targets.get(i)
        if img is None:
            out[i] = np.tile(np.array(_default_colour(slot.material), np.float32), (2, 2, 1))
            continue
        if img.name not in cache:
            cache[img.name] = ai_tex_nodes.composite(img, below)
        out[i] = cache[img.name]
    return out


def render_solid(obj, view, below):
    """(render with alpha = silhouette, flat image on grey with alpha 1) of the model from `view`."""
    color, _ = render_view(view, mesh_arrays(obj), textures(obj, below), None, ss=1)
    a = color[..., 3:4]
    flat = np.concatenate([color[..., :3] * a + BACKGROUND * (1 - a), np.ones_like(a)], axis=-1)
    return color, flat.astype(np.float32)


def reference_png(img, limit=SIZE):
    if img is None or img.size[0] == 0:
        return None
    ref = vc.image_to_array(img)
    rh, rw = ref.shape[:2]
    f = min(1.0, limit / max(rw, rh))
    return vc.png_bytes(vei.resize(ref, max(1, round(rw * f)), max(1, round(rh * f))))
